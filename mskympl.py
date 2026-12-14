#!/usr/bin/python3
# マウスとキーボードからの入力を読み取る
# 2022 10/18 Yasushi Honda
# Xbox コントローラーがつながっていれば，その値をマウスの代わりに返す (tabs/xbox_pad.py)．
# つながっていなければ従来どおりマウスで操作できる．

import matplotlib.patches as patches
import matplotlib.pyplot as plt
import time

try:
    from tabs import xbox_pad
except ImportError:
    try:
        import xbox_pad
    except ImportError:
        xbox_pad = None

class Mouse_and_keyinput():
    def __init__(self,fig,ax):
        self.fig=fig
        self.ax=ax
        self.wheel=0
        self.x=0
        self.y=0
        self.key='c'
        self.run=0
        self.ln_v = self.ax.axvline(0)
        self.ln_h = self.ax.axhline(0)
        rect = patches.Rectangle( (-60, -60), width=120, height=120, linewidth=2, edgecolor="green",
               facecolor="green", alpha=0.2,)
        ellipse = patches.Ellipse( (0, 0), width=100, height=100, angle=360, linewidth=2,
                                  edgecolor="yellow", facecolor="none", alpha=0.2,)
        self.ax.add_patch(ellipse)
        self.pad = xbox_pad.shared() if xbox_pad is not None else None
        self.pad_used = False  # コントローラーで操縦中だったか (切断時の停止用)

    def motion(self,event):
        if event.xdata!=None:
            self.x=event.xdata
            #print(self.x)

        if event.ydata!=None:
            self.y=event.ydata
            #print(self.y)

        #self.ln_v.set_xdata(self.x)
        #self.ln_h.set_ydata(self.y)

 
    def wheel_scroll(self,event):
        if self.wheel < 20:
            dw = 4
        elif self.wheel < 30:
            dw = 2
        else:
            dw = 1
        if event.button == "up":
            self.wheel += dw
 
        if event.button == "down":
            self.wheel -= dw

    def key_press(self,event):
        self.key=event.key

    def button(self,event):
        if event.button==1:
            self.pad_used = False  # マウスで操縦を引き継ぐ
            if self.run==1:
                self.run=0 # 送信停止
                self.ax.set_facecolor('black') 
            else:
                self.run=1 # 送信開始
                self.ax.set_facecolor('pink') 
        if event.button==2:
            self.key='c'
        if event.button==3:
            self.key='q'
            if self.run==1:
                self.run=0 # 送信停止
                self.ax.set_facecolor('pink') 

    def connect(self):
        self.fig.canvas.mpl_connect('button_press_event', self.button)
        self.fig.canvas.mpl_connect('motion_notify_event', self.motion)
        self.fig.canvas.mpl_connect('scroll_event', self.wheel_scroll)
        self.fig.canvas.mpl_connect('key_press_event', self.key_press)
        if self.pad is not None:
            self.pad.start()
            self._start_record_poll()

    # ---- コントローラーの録画ボタン -> 制御パネルの「データ録画」ボタン ----
    RECORD_BUTTON_TEXT = "データ録画"

    def _start_record_poll(self):
        """Tk のメインスレッドで定期的に録画要求を確認する (Tk はスレッドから触れないため)．"""
        try:
            self._tk = self.fig.canvas.get_tk_widget()
        except Exception:
            return   # Tk 以外のキャンバス (テスト用など) では何もしない
        self._tk.after(50, self._poll_record)

    def _find_button(self, w):
        import tkinter as tk
        for c in w.winfo_children():
            try:
                if isinstance(c, tk.Button) and str(c.cget("text")).strip().startswith(self.RECORD_BUTTON_TEXT):
                    return c
            except Exception:
                pass
            r = self._find_button(c)
            if r is not None:
                return r
        return None

    def _poll_record(self):
        try:
            if not self._tk.winfo_exists():
                return   # パネルが閉じられた
        except Exception:
            return
        if self.pad.take_record_request():
            try:
                b = self._find_button(self._tk.winfo_toplevel())
                if b is not None:
                    b.invoke()   # マウスでクリックしたのと同じ
                else:
                    print("mskympl: 「" + self.RECORD_BUTTON_TEXT + "」ボタンがこのパネルにありません．")
            except Exception as e:
                print("mskympl: データ録画ボタンでエラー:", e)   # 通信 ON の前に押した等
        try:
            self._tk.after(50, self._poll_record)
        except Exception:
            pass

    def get_value(self):
        if self.pad is not None and self.pad.connected:
            # Xbox: 左スティック上下 = y (前後), 右スティック左右 = x (旋回)
            px, py, prun, pkey = self.pad.get()
            if pkey is not None:
                self.key = pkey
            self.pad_used = True
            return px, py, self.wheel, self.key, prun
        if self.pad_used:
            # 操縦中にコントローラーが外れた: run=0 だと前回の速度が保持されるので
            # x=y=0, run=1 で止める．マウス左クリックでマウス操縦に戻る．
            return 0.0, 0.0, self.wheel, self.key, 1
        return self.x,self.y,self.wheel,self.key,self.run

    def reset_key(self):
        self.key=' '

    def close(self):
        self.wheel=0
        self.x=0
        self.y=0
        self.key=' '
        self.run=0
        if self.pad is not None:
            self.pad.reset()  # 読み取りスレッドは止めない (通信 ON で再び使える)

if __name__=='__main__':

    fig, ax = plt.subplots()
    msky=Mouse_and_keyinput(fig, ax)
 
    plt.title('Control plane',fontsize=20)
    plt.text(s="Input 'e' to execute",x=-0.9,y=0.9,fontsize=20)
    plt.text(s="Input 'q' to quit",x=-0.9,y=0.8,fontsize=20)
    plt.xlim(-1,1)
    plt.ylim(-1,1)
    ln_v = plt.axvline(0,color='red')
    ln_h = plt.axhline(0,color='green')
   
    msky.connect() 

    key='c'
    while key!='q':
        x,y,wheel,key,run=msky.get_value()
        print("\r %6.3f %6.3f %6d %6s" % (x,y,wheel,key),end='')
        plt.pause(0.05)
