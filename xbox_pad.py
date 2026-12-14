#!/usr/bin/python3
# xbox_pad.py
# ゲームコントローラー (Xbox / PS3) の入力を読み取る (tabs/mskympl.py から使う)
# ボタンは位置で対応させているので，どちらのコントローラーでも同じ場所を押せばよい．
#
# 操作:                       Xbox          PS3
#   前進・後退 (マウスの y)    左スティック上下 (同じ)
#   旋回       (マウスの x)    右スティック左右 (同じ)
#   スティックを離す           中央に戻る -> 減速して停止
#   速度ギア 下げる / 上げる   LB / RB       L1 / R1
#   旋回ギア 下げる / 上げる   十字キー ← / → (同じ)
#   Keep (速度を保持) on/off   Y             △      (マウス左クリックの run=0 に相当)
#   緊急停止                   B             ○      (すぐに x=y=0, Keep 解除)
#   'c'                        START (≡)     START  (マウス中クリックに相当)
#   'q' 終了                   BACK (⧉)      SELECT (マウス右クリックに相当)
#   データ録画 on/off          A             ×      (長押し．制御パネルの「データ録画」ボタンを押す)
#   ギアを変えると短く振動する (上限・下限では長く)．現在のギアはターミナルに表示．
#   両方つないだときは先に見つかった方を使い，抜けたらもう一方に切り替わる．
#
# PS3 (DUALSHOCK 3) の注意: USB でつないだら PS ボタンを 1 回押す (押すまで値を送ってこない)．
#
# 注意: ロボット側 run_robot.py は run=0 を受け取るとモーター値を更新しない
# (前回の速度を保持する)．そのため停止は「run=1 かつ x=y=0」で行う．
# コントローラーが外れたときも run=1, x=y=0 にしてロボットを止める．
#
# 必要: sudo apt install python3-pygame  (または pip install pygame, 2.0 以上)
# 確認: python3 tabs/xbox_pad.py          (スティック値と左右モーター値の見込みを表示)
#       python3 tabs/xbox_pad.py --check  (つながっている機器とボタン番号を表示．認識されないとき用)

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

# スティックの遊び．古い PS3 コントローラーはスティックが中央に戻りきらないことが多いので大きめ．
# 離しているのにロボットが少し動くときは，その種類の値を上げる．
DEADZONE = {"xbox": 0.10, "ps3": 0.15}
POLL = 0.005      # 読み取り周期 [s]
RUMBLE = True     # ギア変更時に振動させる

# データ録画ボタン (制御パネルの「データ録画」) を押すコントローラーのボタンと長押し時間 [s]．
# 録画をやり直すと同じファイルが上書きされるので，うっかり押さないよう長押しにしている．0 で即時．
RECORD_HOLD = 0.4
# ============================================================

# SDL が知らない機種 (互換品など) のときに使う生ジョイスティック番号．
# Xbox は Linux xpad ドライバ，PS3 は Linux hid-sony ドライバの並び
# (deepl-ssr/ps34flying1.py が使っている番号: 右スティック=軸3,4  L3=11  R3=12 と同じ)．
# 十字キーは hat があれば hat，なければ LEFT/RIGHT のボタン番号．
RAW = {
    "xbox": dict(LY=1, RX=3, A=0, B=1, Y=3, LB=4, RB=5, BACK=6, START=7, LEFT=None, RIGHT=None),
    "ps3":  dict(LY=1, RX=3, A=0, B=1, Y=2, LB=4, RB=5, BACK=8, START=9, LEFT=15, RIGHT=16),
}
# 名前にこれが含まれていれば PS3 として扱う (小文字で比較)
PS3_NAMES = ("ps3", "playstation(r)3", "playstation 3", "sixaxis", "dualshock 3",
             "shanwan", "gasia", "greenasia", "ps(r) gamepad")
# PS3 などで別デバイスとして見える体感センサーなど．操縦には使わない．
SKIP_NAMES = ("motion sensors", "touchpad", "accelerometer")


def kind_of(name):
    n = (name or "").lower()
    return "ps3" if any(k in n for k in PS3_NAMES) else "xbox"


def skip_device(name):
    n = (name or "").lower()
    return any(k in n for k in SKIP_NAMES)


def deadzone(v, dz=0.10):
    """遊びの範囲は 0．外側は 0..1 に引き伸ばして起動時の段差をなくす．"""
    a = abs(v)
    if a < dz:
        return 0.0
    s = min(1.0, (a - dz) / (1.0 - dz))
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

    def update(self, ly, rx, dt, dz=0.10):
        """ly, rx: スティック生値 (-1..1, SDL は下向きが正)．dz: 遊び．戻り値: 送る (x, y)．"""
        tv = expo(-deadzone(ly, dz), SPEED_EXPO) * self.speed()   # 上に倒す = 前進
        tw = expo(deadzone(rx, dz), TURN_EXPO) * self.turn()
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
        self.kind = ""      # "xbox" か "ps3"
        self.available = pygame is not None
        self._alive = False
        self._iid = None    # 使っている機器の instance id (抜けたかの判定用)
        self._record_req = False   # データ録画ボタンを押す要求 (Tk 側が take_record_request で受け取る)
        self._a_since = None       # 録画ボタンを押し始めた時刻
        self._a_fired = False      # この押下ですでに要求を出したか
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
        """SDL が機種を知っているコントローラー (Xbox, PS3 など) を優先して開く．
        なければ生ジョイスティックを名前から Xbox / PS3 の番号表で読む．
        戻り値: (読み方, デバイス, 名前, 種類) または None．
        抜き挿しは SDL がイベントで追跡するので，ここでサブシステムを作り直さない．"""
        pygame.event.get()   # 抜き挿しを反映させる
        cands = []
        for i in range(pygame.joystick.get_count()):
            try:
                js = pygame.joystick.Joystick(i)
                js.init()
            except Exception:
                continue
            name = js.get_name()   # 機器そのものの名前 (体感センサー等の判定に使う)
            if skip_device(name) or js.get_numaxes() < 4:
                continue
            cands.append((i, js, name))
        if self.index >= len(cands):
            return None
        i, js, name = cands[self.index]
        try:
            self._iid = js.get_instance_id()
        except Exception:
            self._iid = None
        if sdl_ctrl is not None:
            try:
                if sdl_ctrl.is_controller(i):
                    dev = sdl_ctrl.Controller(i)
                    mapped = sdl_ctrl.name_forindex(i) or ""
                    return ("ctrl", dev, name, kind_of(mapped + " " + name))
            except Exception:
                pass
        return ("raw", js, name, kind_of(name))

    def _read(self, how, dev, kind="xbox"):
        """軸 (ly, rx) とボタンの dict を返す．軸は -1..1．"""
        if how == "ctrl":
            if not dev.attached():
                raise pygame.error("detached")
            C = pygame
            ly = dev.get_axis(C.CONTROLLER_AXIS_LEFTY) / 32767.0
            rx = dev.get_axis(C.CONTROLLER_AXIS_RIGHTX) / 32767.0
            btn = dict(
                A=dev.get_button(C.CONTROLLER_BUTTON_A),
                B=dev.get_button(C.CONTROLLER_BUTTON_B),
                Y=dev.get_button(C.CONTROLLER_BUTTON_Y),
                BACK=dev.get_button(C.CONTROLLER_BUTTON_BACK),
                START=dev.get_button(C.CONTROLLER_BUTTON_START),
                LB=dev.get_button(C.CONTROLLER_BUTTON_LEFTSHOULDER),
                RB=dev.get_button(C.CONTROLLER_BUTTON_RIGHTSHOULDER),
                LEFT=dev.get_button(C.CONTROLLER_BUTTON_DPAD_LEFT),
                RIGHT=dev.get_button(C.CONTROLLER_BUTTON_DPAD_RIGHT))
        else:
            m = RAW[kind]
            nb = dev.get_numbuttons()
            b = lambda i: dev.get_button(i) if i is not None and i < nb else 0
            ly = dev.get_axis(m["LY"])
            rx = dev.get_axis(m["RX"])
            btn = {k: b(m[k]) for k in ("A", "B", "Y", "BACK", "START", "LB", "RB", "LEFT", "RIGHT")}
            if dev.get_numhats() > 0:
                hx = dev.get_hat(0)[0]
                btn["LEFT"] = btn["LEFT"] or (1 if hx < 0 else 0)
                btn["RIGHT"] = btn["RIGHT"] or (1 if hx > 0 else 0)
        return ly, rx, btn

    def _check_removed(self):
        """イベントを読み捨てつつ，使っている機器が抜かれたら例外を出す．
        (読み捨てないと SDL のイベントキューに溜まり続ける)"""
        removed = (pygame.JOYDEVICEREMOVED, getattr(pygame, "CONTROLLERDEVICEREMOVED", -1))
        for ev in pygame.event.get():
            if ev.type in removed:
                iid = getattr(ev, "instance_id", None)
                if self._iid is None or iid is None or iid == self._iid:
                    raise RuntimeError("removed")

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
        if sdl_ctrl is not None:
            try:
                sdl_ctrl.init()
            except Exception:
                pass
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
                self.kind = opened[3]
                self.connected = True
                prev = {}
                how = "SDL 標準配列" if opened[0] == "ctrl" else "番号表"
                print(f"xbox_pad: 接続 {self.name} ({self.kind.upper()}, {how})")
                self._show_gear()
            try:
                self._check_removed()
                ly, rx, btn = self._read(opened[0], opened[1], self.kind)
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
                    record = False
                    if btn.get("A"):
                        if self._a_since is None:
                            self._a_since, self._a_fired = now, False
                        if not self._a_fired and now - self._a_since >= RECORD_HOLD:
                            self._a_fired = True
                            self._record_req = True
                            record = True
                    else:
                        self._a_since = None
                    if btn["B"]:
                        self.keep = False
                        self.feel.stop()
                        x = y = 0.0
                    elif self.keep:
                        x, y = self.x, self.y   # Keep 中は送る値を変えない (ロボット側も保持)
                    else:
                        x, y = self.feel.update(ly, rx, dt, DEADZONE.get(self.kind, 0.10))
                    self.x, self.y = x, y
                    self.run = 0 if self.keep else 1
                if shifted is not None:
                    self._rumble(opened[1], shifted)
                    self._show_gear()
                if record:
                    print("xbox_pad: データ録画ボタン")
                    if RUMBLE and hasattr(opened[1], "rumble"):
                        try:
                            opened[1].rumble(0.7, 0.7, 250)
                        except Exception:
                            pass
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

    def take_record_request(self):
        """データ録画ボタンの要求があれば True を返して消す．"""
        with self._lock:
            r = self._record_req
            self._record_req = False
            return r

    def reset(self):
        with self._lock:
            self.keep = False
            self.feel.stop()
            self.x = self.y = 0.0
            self.run = 1
            self.key = None
            self._record_req = False


_shared = None


def shared():
    """プロセスで 1 つだけの XboxPad を返す．制御パネルを何枚開いても読み取りスレッドは 1 本．
    (複数のパネルで「通信 ON」にすると，どのロボットもコントローラーに従うので注意)"""
    global _shared
    if _shared is None:
        _shared = XboxPad()
    return _shared


def check():
    """つながっている機器と生の軸・ボタン番号を表示する．認識されない手柄の調査用．"""
    pygame.display.init()
    pygame.joystick.init()
    if sdl_ctrl is not None:
        sdl_ctrl.init()
    n = pygame.joystick.get_count()
    print(f"pygame {pygame.version.ver} / SDL {'.'.join(map(str, pygame.get_sdl_version()))}  機器数: {n}")
    if n == 0:
        print("コントローラーが見つかりません．USB を挿し直す / PS3 は PS ボタンを押す．")
        return
    devs = []
    for i in range(n):
        js = pygame.joystick.Joystick(i)
        js.init()
        name = js.get_name()
        std = sdl_ctrl is not None and sdl_ctrl.is_controller(i)
        guid = js.get_guid() if hasattr(js, "get_guid") else "?"
        note = "使わない(センサー等)" if skip_device(name) else ("SDL 標準配列で読む" if std else f"番号表({kind_of(name).upper()})で読む")
        print(f" [{i}] {name}  GUID={guid}  軸={js.get_numaxes()} ボタン={js.get_numbuttons()} hat={js.get_numhats()}  -> {note}")
        devs.append(js)
    js = next((d for d in devs if not skip_device(d.get_name())), devs[0])
    print(f"\n[{js.get_instance_id() if hasattr(js, 'get_instance_id') else ''}] {js.get_name()} の生の値．"
          "スティックを倒す・ボタンを押すと番号がわかる．Ctrl-C で終了．")
    try:
        while True:
            pygame.event.pump()
            ax = " ".join(f"{i}:{js.get_axis(i):+.2f}" for i in range(js.get_numaxes()))
            pressed = [str(i) for i in range(js.get_numbuttons()) if js.get_button(i)]
            hats = " ".join(str(js.get_hat(i)) for i in range(js.get_numhats()))
            print(f"\r 軸 {ax} | 押しているボタン [{','.join(pressed):10s}] hat {hats}   ", end="")
            time.sleep(0.05)
    except KeyboardInterrupt:
        print()


if __name__ == '__main__':
    if "--check" in sys.argv:
        check()
        sys.exit(0)
    pad = XboxPad()
    pad.start()
    print("スティックとボタンを操作してください．Ctrl-C で終了．")
    try:
        while True:
            x, y, run, k = pad.get()
            L, R = to_motor(x, y)
            st = f"{pad.kind.upper()} {pad.name}"[:20] if pad.connected else "未接続"
            print(f"\r {st:20s} x={x:6.1f} y={y:6.1f} -> モーター L={L:6.1f} R={R:6.1f} "
                  f"run={run} keep={int(pad.keep)} key={k or ' '}   ", end='')
            time.sleep(0.05)
    except KeyboardInterrupt:
        pad.stop()
        print()
