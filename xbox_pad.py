#!/usr/bin/python3
# xbox_pad.py
# Xbox コントローラーの入力を読み取る (tabs/mskympl.py から使う)
#
# 操作:
#   左スティック 上下 : 前進・後退   (マウスの y に相当)
#   右スティック 左右 : 旋回         (マウスの x に相当)
#   スティックを離す   : 中央に戻る -> 減速して停止
#   LB / RB            : 速度ギア 下げる / 上げる
#   十字キー ← / →     : 旋回ギア 下げる / 上げる
#   Y ボタン           : Keep (現在の速度を保持) の on/off   (マウス左クリックの run=0 に相当)
#   B ボタン           : 緊急停止 (すぐに x=y=0, Keep 解除)
#   START (≡) ボタン   : 'c'       (マウス中クリックに相当)
#   BACK  (⧉) ボタン   : 'q' 終了  (マウス右クリックに相当)
#   ギアを変えると短く振動する (上限・下限では長く)．現在のギアはターミナルに表示．
#
# 注意: ロボット側 run_robot.py は run=0 を受け取るとモーター値を更新しない
# (前回の速度を保持する)．そのため停止は「run=1 かつ x=y=0」で行う．
# コントローラーが外れたときも run=1, x=y=0 にしてロボットを止める．
#
# 必要: sudo apt install python3-pygame  (または pip install pygame, 2.0 以上)
# 確認: python3 tabs/xbox_pad.py   (スティック値と左右モーター値の見込みを表示)

import os
import sys
import threading
import time

# pygame のウィンドウは使わない．Tk と干渉しないよう dummy ドライバにする
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", "1")
os.environ.setdefault("SDL_NO_SIGNAL_HANDLERS", "1")  # Ctrl-C を SDL に取られないように
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

try:
    import pygame
    try:
        from pygame._sdl2 import controller as sdl_ctrl  # Xbox 配列に正規化された API
    except Exception:
        sdl_ctrl = None
except Exception:
    pygame = None
    sdl_ctrl = None

# ================= 手触りの調整用パラメータ =================
# ロボット側のゲイン (deepl-ssr/modules/ssr3_motor.py の Assign.update: gainX, gainY)．
# ロボットは 送った値 × ゲイン をモーター値にして ±100 で切る．
# SSR3 は 1.5 なので，67 を送った時点でモーターは 100%．ここで割り戻して
# 「スティックを倒しきったとき = モーター 100%」にする．別のロボットでは値を合わせる
# (ssr5_motor.py なら GAIN_Y=1.0, GAIN_X=0.5)．
ROBOT_GAIN_Y = 1.5
ROBOT_GAIN_X = 1.5

# ギア: スティックを倒しきったときのモーター値の割合．LB/RB と 十字キー←/→ で切り替える．
SPEED_GEARS = [0.20, 0.30, 0.45, 0.65, 0.85, 1.00]
TURN_GEARS = [0.15, 0.25, 0.35, 0.50, 0.70, 1.00]
SPEED_GEAR_START = 1   # 起動時のギア (0 始まり) -> 30%
TURN_GEAR_START = 1    # -> 25%

# カーブ: 0 = 直線，1 = 3 乗．大きいほど中央付近が細かく，倒しきると最大値は同じ．
SPEED_EXPO = 0.4
TURN_EXPO = 0.6

# なめらかさ: 0 から最大まで変化するのにかかる時間 [s]．0 にすると即座に反映．
# 減速 (スティックを戻す) は加速より速くして，離せばすぐ止まるようにする．
SPEED_ACCEL_TIME = 0.35
SPEED_DECEL_TIME = 0.12
TURN_ACCEL_TIME = 0.20
TURN_DECEL_TIME = 0.08

TURN_INVERT = False   # 旋回の向きが逆に感じるときは True
SPEED_INVERT = False  # 前後が逆のときは True

DEADZONE = 0.10   # スティックの遊び
POLL = 0.005      # 読み取り周期 [s]
RUMBLE = True     # ギア変更時に振動させる
# ============================================================

# GameController API が使えないときの生ジョイスティック番号 (Linux xpad ドライバ)
RAW = dict(LY=1, RX=3, B=1, Y=3, LB=4, RB=5, BACK=6, START=7)


def deadzone(v):
    """遊びの範囲は 0．外側は 0..1 に引き伸ばして起動時の段差をなくす．"""
    a = abs(v)
    if a < DEADZONE:
        return 0.0
    s = min(1.0, (a - DEADZONE) / (1.0 - DEADZONE))
    return s if v > 0 else -s


def expo(v, e):
    """中央付近をゆるやかにするカーブ．v, 戻り値とも -1..1．"""
    return (1.0 - e) * v + e * v * v * v


def approach(cur, target, dt, accel_time, decel_time):
    """cur を target へ近づける．遠ざかる向き (加速) は accel_time，戻る向きは decel_time．"""
    accel = target != 0.0 and (cur == 0.0 or (cur > 0) == (target > 0)) and abs(target) > abs(cur)
    t = accel_time if accel else decel_time
    if t <= 0.0:
        return target
    step = dt / t
    if abs(target - cur) <= step:
        return target
    return cur + step if target > cur else cur - step


def to_motor(x, y):
    """送る (x, y) からロボットが計算する左右モーター値 (ssr3_motor の式)．表示・確認用．"""
    clip = lambda v: max(-100.0, min(100.0, v))
    return (clip(-ROBOT_GAIN_Y * y + ROBOT_GAIN_X * x),
            clip(-ROBOT_GAIN_Y * y - ROBOT_GAIN_X * x))


class Feel():
    """スティック値 -> 送る (x, y)．ギア・カーブ・なめらかさ・飽和の処理をまとめたもの．"""

    def __init__(self):
        self.speed_gear = SPEED_GEAR_START
        self.turn_gear = TURN_GEAR_START
        self.v = 0.0   # 前後 -1..1 (ギア適用後，なめらか処理後)
        self.w = 0.0   # 旋回 -1..1

    def speed(self):
        return SPEED_GEARS[self.speed_gear]

    def turn(self):
        return TURN_GEARS[self.turn_gear]

    def shift_speed(self, d):
        """ギアを変える．変わったら True，端で変わらなければ False．"""
        g = max(0, min(len(SPEED_GEARS) - 1, self.speed_gear + d))
        changed = g != self.speed_gear
        self.speed_gear = g
        return changed

    def shift_turn(self, d):
        g = max(0, min(len(TURN_GEARS) - 1, self.turn_gear + d))
        changed = g != self.turn_gear
        self.turn_gear = g
        return changed

    def stop(self):
        self.v = self.w = 0.0

    def update(self, ly, rx, dt):
        """ly, rx: スティック生値 (-1..1, SDL は下向きが正)．戻り値: 送る (x, y)．"""
        tv = expo(-deadzone(ly), SPEED_EXPO) * self.speed()   # 上に倒す = 前進
        tw = expo(deadzone(rx), TURN_EXPO) * self.turn()
        if SPEED_INVERT:
            tv = -tv
        if TURN_INVERT:
            tw = -tw
        self.v = approach(self.v, tv, dt, SPEED_ACCEL_TIME, SPEED_DECEL_TIME)
        self.w = approach(self.w, tw, dt, TURN_ACCEL_TIME, TURN_DECEL_TIME)

        # モーター値 (-100..100) で考える．旋回を優先し，残りを前後に回す．
        # こうしないと全速前進中は片側が 100 で切られて曲がれなくなる．
        turn_m = self.w * 100.0
        room = 100.0 - abs(turn_m)
        fwd_m = max(-room, min(room, self.v * 100.0))
        x = turn_m / ROBOT_GAIN_X
        y = fwd_m / ROBOT_GAIN_Y
        return x + 0.0, y + 0.0   # -0.0 を 0.0 に


class XboxPad():
    def __init__(self, index=0):
        self.index = index
        self.feel = Feel()
        self.x = 0.0
        self.y = 0.0
        self.run = 1        # 初期状態は「停止」(x=y=0, run=1)
        self.keep = False
        self.key = None     # 押されたボタン由来のキー．読んだら None に戻す
        self.connected = False
        self.name = ""
        self.available = pygame is not None
        self._alive = False
        self._lock = threading.Lock()

    def start(self):
        if not self.available:
            print("xbox_pad: pygame がないのでマウスのみで操作します．")
            return
        if self._alive:
            return
        self._alive = True
        threading.Thread(target=self._loop, daemon=True).start()

    def stop(self):
        self._alive = False

    # ---- 読み取りスレッド ----
    def _open(self):
        """Xbox(GameController) を優先して開く．なければ生ジョイスティック．"""
        if sdl_ctrl is not None:
            try:
                sdl_ctrl.quit()
                sdl_ctrl.init()
                for i in range(sdl_ctrl.get_count()):
                    if sdl_ctrl.is_controller(i):
                        dev = sdl_ctrl.Controller(i)
                        return ("ctrl", dev, sdl_ctrl.name_forindex(i) or "controller")
            except Exception:
                pass
        pygame.joystick.quit()
        pygame.joystick.init()
        if pygame.joystick.get_count() > self.index:
            js = pygame.joystick.Joystick(self.index)
            js.init()
            return ("raw", js, js.get_name())
        return None

    def _read(self, kind, dev):
        """軸 (ly, rx) とボタンの dict を返す．軸は -1..1．"""
        if kind == "ctrl":
            if not dev.attached():
                raise pygame.error("detached")
            C = pygame
            ly = dev.get_axis(C.CONTROLLER_AXIS_LEFTY) / 32767.0
            rx = dev.get_axis(C.CONTROLLER_AXIS_RIGHTX) / 32767.0
            btn = dict(
                B=dev.get_button(C.CONTROLLER_BUTTON_B),
                Y=dev.get_button(C.CONTROLLER_BUTTON_Y),
                BACK=dev.get_button(C.CONTROLLER_BUTTON_BACK),
                START=dev.get_button(C.CONTROLLER_BUTTON_START),
                LB=dev.get_button(C.CONTROLLER_BUTTON_LEFTSHOULDER),
                RB=dev.get_button(C.CONTROLLER_BUTTON_RIGHTSHOULDER),
                LEFT=dev.get_button(C.CONTROLLER_BUTTON_DPAD_LEFT),
                RIGHT=dev.get_button(C.CONTROLLER_BUTTON_DPAD_RIGHT))
        else:
            ly = dev.get_axis(RAW["LY"])
            rx = dev.get_axis(RAW["RX"])
            hx = dev.get_hat(0)[0] if dev.get_numhats() > 0 else 0
            btn = {k: dev.get_button(RAW[k]) for k in ("B", "Y", "BACK", "START", "LB", "RB")}
            btn["LEFT"] = 1 if hx < 0 else 0
            btn["RIGHT"] = 1 if hx > 0 else 0
        return ly, rx, btn

    def _rumble(self, dev, changed):
        """ギア変更の合図．変わったら短く，端で変わらなければ長めに．"""
        if not RUMBLE or not hasattr(dev, "rumble"):
            return
        try:
            if changed:
                dev.rumble(0.0, 0.5, 60)
            else:
                dev.rumble(0.6, 0.0, 200)
        except Exception:
            pass

    def _show_gear(self):
        f = self.feel
        print(f"xbox_pad: 速度ギア {f.speed_gear + 1}/{len(SPEED_GEARS)} ({f.speed() * 100:.0f}%)  "
              f"旋回ギア {f.turn_gear + 1}/{len(TURN_GEARS)} ({f.turn() * 100:.0f}%)")

    def _loop(self):
        try:
            pygame.display.init()   # event.pump に必要 (dummy なので窓は出ない)
        except Exception:
            pass
        pygame.joystick.init()
        opened = None
        prev = {}
        last = time.time()
        while self._alive:
            if opened is None:
                opened = self._open()
                if opened is None:
                    self._lost()
                    time.sleep(0.5)
                    continue
                self.name = opened[2]
                self.connected = True
                prev = {}
                print(f"xbox_pad: 接続 {self.name}")
                self._show_gear()
            try:
                pygame.event.pump()
                ly, rx, btn = self._read(opened[0], opened[1])
                now = time.time()
                dt = min(0.1, now - last)
                last = now
                down = lambda k: btn[k] and not prev.get(k, 0)   # 押した瞬間
                with self._lock:
                    if down("Y"):
                        self.keep = not self.keep
                    if down("BACK"):
                        self.key = 'q'
                    if down("START"):
                        self.key = 'c'
                    shifted = None
                    if down("RB"):
                        shifted = self.feel.shift_speed(+1)
                    if down("LB"):
                        shifted = self.feel.shift_speed(-1)
                    if down("RIGHT"):
                        shifted = self.feel.shift_turn(+1)
                    if down("LEFT"):
                        shifted = self.feel.shift_turn(-1)
                    if btn["B"]:
                        self.keep = False
                        self.feel.stop()
                        x = y = 0.0
                    elif self.keep:
                        x, y = self.x, self.y   # Keep 中は送る値を変えない (ロボット側も保持)
                    else:
                        x, y = self.feel.update(ly, rx, dt)
                    self.x, self.y = x, y
                    self.run = 0 if self.keep else 1
                if shifted is not None:
                    self._rumble(opened[1], shifted)
                    self._show_gear()
                prev = btn
            except Exception:
                print("xbox_pad: 切断されました．停止値を送ります．")
                opened = None
                self._lost()
            time.sleep(POLL)

    def _lost(self):
        with self._lock:
            self.connected = False
            self.keep = False
            self.feel.stop()
            self.x = self.y = 0.0
            self.run = 1

    # ---- 呼び出し側 (mskympl) から使う ----
    def get(self):
        """(x, y, run, key) を返す．key はボタンが押されたときだけ文字，それ以外は None．"""
        with self._lock:
            k = self.key
            self.key = None
            return self.x, self.y, self.run, k

    def reset(self):
        with self._lock:
            self.keep = False
            self.feel.stop()
            self.x = self.y = 0.0
            self.run = 1
            self.key = None


_shared = None


def shared():
    """プロセスで 1 つだけの XboxPad を返す．制御パネルを何枚開いても読み取りスレッドは 1 本．
    (複数のパネルで「通信 ON」にすると，どのロボットもコントローラーに従うので注意)"""
    global _shared
    if _shared is None:
        _shared = XboxPad()
    return _shared


if __name__ == '__main__':
    pad = XboxPad()
    pad.start()
    print("スティックとボタンを操作してください．Ctrl-C で終了．")
    try:
        while True:
            x, y, run, k = pad.get()
            L, R = to_motor(x, y)
            st = pad.name[:20] if pad.connected else "未接続"
            print(f"\r {st:20s} x={x:6.1f} y={y:6.1f} -> モーター L={L:6.1f} R={R:6.1f} "
                  f"run={run} keep={int(pad.keep)} key={k or ' '}   ", end='')
            time.sleep(0.05)
    except KeyboardInterrupt:
        pad.stop()
        print()
