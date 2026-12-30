#!/usr/bin/env python3
"""
Tela da fonte Riden RD6030 para capturar no OBS - MoobTech Solutions.

Le a fonte pelo Wi-Fi (modulo original): a fonte conecta como cliente
TCP neste PC, porta 8080, falando Modbus RTU. Este programa escuta
nessa porta, le os registradores e mostra tensao, corrente e potencia
em numeros grandes, com grafico - pronto pra captura de janela no OBS.

So usa a biblioteca padrao do Python (tkinter incluso). Nada pra instalar.

Uso:
  python tela-fonte-moobtech.py          -> uso normal, com a fonte
  python tela-fonte-moobtech.py --demo   -> dados falsos, pra ver a tela

Antes de abrir: feche o programa oficial da Riden (so um programa pode
escutar a fonte por vez). Depois de abrir, desligue e ligue a fonte:
ela so procura o PC ao ligar.
"""

import math
import socket
import struct
import sys
import threading
import time
import tkinter as tk
from collections import deque

VERSION = "1.0.5"
TCP_PORT = 8080
PSU_ADDR = 1
POLL_INTERVAL_ON = 0.4   # saida ligada: leitura rapida, tela viva
POLL_INTERVAL_OFF = 2.5  # saida desligada: janela longa pras teclas

# Registradores RD60xx (mapa publico Baldanos/rd6006)
REG_MODEL = 0
REG_TEMP_C_SIGN = 4
REG_TEMP_C_VALUE = 5
REG_V_SET = 8
REG_I_SET = 9
REG_V_DISP = 10
REG_I_DISP = 11
REG_P_HI = 12
REG_P_LO = 13
REG_V_IN = 14
REG_PROTECTION = 16  # 0=nenhuma, 1=OVP, 2=OCP
REG_MODE = 17        # 0=CV, 1=CC
REG_OUTPUT = 18      # 0=desligada, 1=ligada
REG_KEYPAD_LOCK = 15  # 1=teclas travadas (a fonte trava ao conectar no PC)
READ_COUNT = 21      # le do registrador 0 ao 20

# Escalas da RD6030: tensao/corrente/potencia com 2 casas decimais
V_SCALE = 100.0
I_SCALE = 100.0
P_SCALE = 100.0
VIN_SCALE = 100.0

# Cores da tela
BG = "#101418"
PANEL = "#171d24"
BORDER = "#f59e0b"      # laranja, estilo FastReader
TEXT = "#f3f4f6"
MUTED = "#9ca3af"
YELLOW = "#facc15"
GREEN_V = "#22e06c"
MAGENTA_W = "#e879f9"
CYAN = "#22d3ee"
ORANGE = "#fb923c"
GREEN = "#4ade80"
RED = "#f87171"


def crc16(data: bytes) -> int:
    """CRC16 Modbus."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc


def build_read_request(addr=PSU_ADDR, start=0, count=READ_COUNT) -> bytes:
    frame = struct.pack(">BBHH", addr, 0x03, start, count)
    return frame + struct.pack("<H", crc16(frame))


def build_unlock_request(addr=PSU_ADDR) -> bytes:
    """Escreve 0 no registrador de trava do teclado.

    A fonte trava as teclas do painel quando um programa de PC esta
    conectado (o programa oficial inclusive manda travar ao abrir, e
    tem o botao "Key Unlock" pra soltar). Aqui a tela destrava
    sozinha, pra ele continuar mexendo na fonte na mao enquanto ela
    aparece no OBS.

    Usa a funcao 0x10 (escrever registradores), que e a que a linha
    RD60xx aceita pra escrita - a 0x06 nao funcionou no teste.
    """
    frame = struct.pack(">BBHHBH", addr, 0x10, REG_KEYPAD_LOCK, 1, 2, 0)
    return frame + struct.pack("<H", crc16(frame))


def build_output_request(on: bool, addr=PSU_ADDR) -> bytes:
    """Liga/desliga a saida escrevendo 1/0 no registrador 18.

    Mesma funcao 0x10 usada pra destravar as teclas. Assim ele
    libera a saida pelo programa, sem pausar a leitura nem ir
    apertar o botao fisico da fonte.
    """
    frame = struct.pack(">BBHHBH", addr, 0x10, REG_OUTPUT, 1, 2,
                        1 if on else 0)
    return frame + struct.pack("<H", crc16(frame))


def parse_response(buffer: bytes):
    """Extrai registradores de uma resposta Modbus RTU (funcao 03).

    Retorna (lista_de_registradores, bytes_consumidos) ou (None, 0)
    se ainda nao chegou o quadro completo.
    """
    if len(buffer) < 5:
        return None, 0
    if buffer[0] != PSU_ADDR:
        return None, 1  # descarta 1 byte e tenta realinhar
    if buffer[1] & 0x80:  # resposta de erro
        if len(buffer) < 5:
            return None, 0
        return None, 5
    if buffer[1] in (0x06, 0x10):  # eco da escrita (destravar teclado)
        if len(buffer) < 8:
            return None, 0
        return None, 8
    if buffer[1] != 0x03:
        return None, 1
    byte_count = buffer[2]
    total = 3 + byte_count + 2
    if len(buffer) < total:
        return None, 0
    frame = buffer[:total]
    if crc16(frame[:-2]) != struct.unpack("<H", frame[-2:])[0]:
        return None, 1  # CRC errado: realinha
    regs = list(struct.unpack(f">{byte_count // 2}H", frame[3:3 + byte_count]))
    return regs, total


class SupplyState:
    def __init__(self):
        self.lock = threading.Lock()
        self.connected = False
        self.peer_ip = ""
        self.status = "Aguardando a fonte conectar..."
        self.regs = None
        self.updated_at = 0.0
        self.paused = False
        self.output_on = False
        self.pending_output = None  # True/False aguardando envio

    def toggle_pause(self):
        with self.lock:
            self.paused = not self.paused
            return self.paused

    def request_output_toggle(self):
        """Pede pra inverter a saida; se estava pausado, retoma."""
        with self.lock:
            self.pending_output = not self.output_on
            self.paused = False
            return self.pending_output

    def take_pending_output(self):
        with self.lock:
            pending, self.pending_output = self.pending_output, None
            return pending

    def is_paused(self):
        with self.lock:
            return self.paused

    def set_status(self, text, connected=False):
        with self.lock:
            self.status = text
            self.connected = connected

    def set_peer_ip(self, ip):
        with self.lock:
            self.peer_ip = ip

    def get_peer_ip(self):
        with self.lock:
            return self.peer_ip

    def set_regs(self, regs):
        with self.lock:
            self.regs = regs
            self.output_on = regs[REG_OUTPUT] != 0
            self.connected = True
            self.updated_at = time.time()
            self.status = "Fonte conectada pelo Wi-Fi"

    def snapshot(self):
        with self.lock:
            return self.connected, self.status, self.regs, self.updated_at


def network_worker(state: SupplyState):
    """Escuta na porta 8080, aceita a fonte e le os registradores."""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        server.bind(("0.0.0.0", TCP_PORT))
    except OSError as e:
        state.set_status(
            f"Porta {TCP_PORT} ocupada ({e}). Feche o programa da Riden "
            "e abra esta tela de novo."
        )
        return
    server.listen(1)

    while True:
        state.set_status("Aguardando a fonte... desligue e ligue a fonte.")
        try:
            conn, addr = server.accept()
        except OSError:
            return
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        conn.settimeout(2.0)
        state.set_peer_ip(addr[0])
        state.set_status(f"Fonte conectou de {addr[0]}, lendo dados...", True)
        buffer = b""
        try:
            while True:
                # Pausa pedida na tela: destrava e para de ler ate
                # ele mandar voltar. Teclas totalmente livres.
                if state.is_paused():
                    conn.sendall(build_unlock_request())
                    while state.is_paused():
                        time.sleep(0.05)
                    buffer = b""
                    continue
                pending = state.take_pending_output()
                if pending is not None:
                    conn.sendall(build_output_request(pending))
                    time.sleep(0.15)
                    buffer = b""
                conn.sendall(build_read_request())
                deadline = time.time() + 1.5
                regs = None
                while time.time() < deadline:
                    try:
                        chunk = conn.recv(4096)
                    except socket.timeout:
                        break
                    if not chunk:
                        raise ConnectionError("fonte desconectou")
                    buffer += chunk
                    while True:
                        regs, consumed = parse_response(buffer)
                        if consumed == 0:
                            break
                        buffer = buffer[consumed:]
                        if regs:
                            break
                    if regs:
                        break
                if regs and len(regs) >= READ_COUNT:
                    state.set_regs(regs)
                # Destrava as teclas DEPOIS de ler: se a leitura
                # retravar o painel, o destravamento e a ultima
                # palavra de cada ciclo.
                try:
                    conn.sendall(build_unlock_request())
                except OSError:
                    raise ConnectionError("fonte desconectou")
                # Saida desligada = fase de ajuste: ciclo lento da
                # janela longa pras teclas. Ligada = tela viva.
                # Espera em pedacinhos pra pausa reagir na hora.
                wait = (POLL_INTERVAL_ON if state.output_on
                        else POLL_INTERVAL_OFF)
                end = time.time() + wait
                while (time.time() < end and not state.is_paused()
                       and state.pending_output is None):
                    time.sleep(0.05)
        except (OSError, ConnectionError):
            state.set_status("Fonte desconectou. Aguardando reconectar...")
        finally:
            try:
                conn.close()
            except OSError:
                pass


def demo_worker(state: SupplyState):
    """Dados falsos pra visualizar a tela sem a fonte."""
    start = time.time()
    while True:
        t = time.time() - start
        v = 12.0 + 0.4 * math.sin(t / 3.0)
        i = max(0.0, 4.5 + 3.5 * math.sin(t / 1.7))
        regs = [0] * READ_COUNT
        regs[REG_MODEL] = 6030
        regs[REG_TEMP_C_VALUE] = 36
        regs[REG_V_SET] = 1240
        regs[REG_I_SET] = 1000
        regs[REG_V_DISP] = int(v * V_SCALE)
        regs[REG_I_DISP] = int(i * I_SCALE)
        power = int(v * i * P_SCALE)
        regs[REG_P_HI] = (power >> 16) & 0xFFFF
        regs[REG_P_LO] = power & 0xFFFF
        regs[REG_V_IN] = 1448
        regs[REG_MODE] = 0
        regs[REG_OUTPUT] = 1
        state.set_regs(regs)
        time.sleep(POLL_INTERVAL_ON)


class App:
    """Tela vertical igual a da fonte: tensao em cima, corrente no
    meio, potencia embaixo. So isso - pronta pra encostar na lateral
    da cena do OBS."""

    def __init__(self, root, state: SupplyState):
        self.root = root
        self.state = state

        root.title(f"Fonte RD6030 - MoobTech Solutions v{VERSION}")
        root.configure(bg=BG)
        root.geometry("740x400")
        root.minsize(600, 320)

        main = tk.Frame(root, bg=BG)
        main.pack(fill="both", expand=True, padx=12, pady=12)

        main.columnconfigure(0, weight=2)
        main.columnconfigure(1, weight=3)
        main.rowconfigure(0, weight=1)
        panel = tk.Frame(main, bg="#05070a", highlightbackground=BORDER,
                         highlightthickness=3)
        panel.grid(row=0, column=0, sticky="nsew")

        self.lbl_v = self._row(panel, GREEN_V, "V")
        self.lbl_i = self._row(panel, CYAN, "A")
        self.lbl_p = self._row(panel, MAGENTA_W, "W")

        graph_frame = tk.Frame(main, bg="#05070a",
                               highlightbackground=BORDER,
                               highlightthickness=3)
        graph_frame.grid(row=0, column=1, sticky="nsew", padx=(12, 0))
        header = tk.Frame(graph_frame, bg="#05070a")
        header.pack(fill="x", padx=10, pady=(8, 0))
        self.graph_window = 30.0  # segundos visiveis; menor = mais rapido
        speed = tk.Frame(header, bg="#05070a")
        speed.pack(side="right")
        tk.Label(speed, text="Velocidade:", bg="#05070a", fg=MUTED,
                 font=("Segoe UI", 11)).pack(side="left", padx=(0, 6))
        tk.Button(speed, text=" - ", command=lambda: self._speed(1),
                  bg="#374151", fg=TEXT, font=("Segoe UI", 11, "bold"),
                  relief="flat", cursor="hand2").pack(side="left")
        self.lbl_speed = tk.Label(speed, text="30s", bg="#05070a",
                                  fg=TEXT, font=("Segoe UI", 11, "bold"),
                                  width=5)
        self.lbl_speed.pack(side="left")
        tk.Button(speed, text=" + ", command=lambda: self._speed(-1),
                  bg="#374151", fg=TEXT, font=("Segoe UI", 11, "bold"),
                  relief="flat", cursor="hand2").pack(side="left")
        self.canvas = tk.Canvas(graph_frame, bg="#05070a",
                                highlightthickness=0)
        self.canvas.pack(fill="both", expand=True, padx=10, pady=10)
        self.history = []  # (tempo, volts, amps)
        self.last_sample_at = 0.0

        bottom = tk.Frame(root, bg=BG)
        bottom.pack(fill="x", padx=12, pady=(0, 10))
        self.bottom = bottom
        self.lbl_status = tk.Label(bottom, text="", bg=BG, fg=MUTED,
                                   font=("Segoe UI", 10))
        self.lbl_status.pack(side="left")
        self.btn_pause = tk.Button(
            bottom, text="Pausar leitura (Espaco)",
            command=self.state.toggle_pause,
            bg="#374151", fg=TEXT, font=("Segoe UI", 11, "bold"),
            relief="flat", padx=12, pady=4, cursor="hand2")
        self.btn_pause.pack(side="right")
        self.btn_obs = tk.Button(
            bottom, text="Modo OBS",
            command=self._toggle_obs,
            bg="#374151", fg=TEXT, font=("Segoe UI", 11, "bold"),
            relief="flat", padx=12, pady=4, cursor="hand2")
        self.btn_obs.pack(side="right", padx=(0, 8))
        self.btn_output = tk.Button(
            bottom, text="Liberar saida",
            command=self.state.request_output_toggle,
            bg="#166534", fg=TEXT, font=("Segoe UI", 11, "bold"),
            relief="flat", padx=12, pady=4, cursor="hand2")
        self.btn_output.pack(side="right", padx=(0, 8))
        self.obs_mode = False
        self._drag = None
        root.bind("<Escape>", lambda e: self._set_obs(False))
        root.bind("<F11>", lambda e: self._toggle_obs())
        root.bind("<Double-Button-1>", lambda e: self._toggle_obs())
        root.bind("<ButtonPress-1>", self._drag_start)
        root.bind("<B1-Motion>", self._drag_move)
        root.bind("<space>", lambda e: self.state.toggle_pause())
        root.bind("<o>", lambda e: self.state.request_output_toggle())
        root.bind("<O>", lambda e: self.state.request_output_toggle())
        root.bind("<Configure>", self._on_resize)

    def _toggle_obs(self):
        self._set_obs(not self.obs_mode)

    def _set_obs(self, on):
        # Modo OBS: some a barra de titulo e a barra inferior,
        # ficam so as caixas dos numeros e o grafico, como no
        # print aprovado. Esc, F11 ou duplo clique volta.
        self.obs_mode = on
        if on:
            self.bottom.pack_forget()
            self.root.overrideredirect(True)
        else:
            self.root.overrideredirect(False)
            self.bottom.pack(fill="x", padx=12, pady=(0, 10))
            self.root.withdraw()
            self.root.deiconify()

    def _drag_start(self, event):
        if self.obs_mode and not isinstance(event.widget, tk.Button):
            self._drag = (event.x_root - self.root.winfo_x(),
                          event.y_root - self.root.winfo_y())

    def _drag_move(self, event):
        if self.obs_mode and self._drag:
            x = event.x_root - self._drag[0]
            y = event.y_root - self._drag[1]
            self.root.geometry(f"+{x}+{y}")

    def _on_resize(self, event):
        if event.widget is not self.root:
            return
        size = max(26, min(76, int(min(event.width / 14,
                                       event.height / 7.5))))
        for lbl in (self.lbl_v, self.lbl_i, self.lbl_p):
            lbl.configure(font=("Consolas", size, "bold"))

        self.root.after(150, self.refresh)

    @staticmethod
    def _row(parent, color, unit):
        frame = tk.Frame(parent, bg="#05070a")
        frame.pack(fill="both", expand=True)
        lbl = tk.Label(frame, text=f"--.--{unit}", bg="#05070a", fg=color,
                       font=("Consolas", 76, "bold"))
        lbl.pack(expand=True)
        return lbl

    def refresh(self):
        connected, status, regs, updated = self.state.snapshot()
        pause = self.state.is_paused()
        stale = time.time() - updated > 4.0 and not pause
        self.btn_pause.configure(
            text="Voltar a medir (Espaco)" if pause
            else "Pausar leitura (Espaco)",
            bg=YELLOW if pause else "#374151",
            fg="#111827" if pause else TEXT)
        self.btn_output.configure(
            text="Desligar saida" if self.state.output_on
            else "Liberar saida",
            bg="#991b1b" if self.state.output_on else "#166534")
        if pause:
            self.lbl_status.configure(
                text="Pausado - teclas livres", fg=YELLOW)
        else:
            ip = self.state.get_peer_ip()
            self.lbl_status.configure(
                text=(f"IP da fonte: {ip}"
                      if connected and not stale and ip
                      else "Conectada" if connected and not stale
                      else "Aguardando fonte..."),
                fg=GREEN if connected and not stale else MUTED)

        if regs and (not stale or pause):
            v = regs[REG_V_DISP] / V_SCALE
            i = regs[REG_I_DISP] / I_SCALE
            p = ((regs[REG_P_HI] << 16) | regs[REG_P_LO]) / P_SCALE
            self.lbl_v.configure(text=f"{v:05.2f}V")
            self.lbl_i.configure(text=f"{i:05.2f}A")
            self.lbl_p.configure(text=f"{p:05.2f}W")
            if updated != self.last_sample_at and not pause:
                self.last_sample_at = updated
                now = time.time()
                self.history.append((now, v, i))
                self.history = [h for h in self.history
                                if now - h[0] <= 180.0]
        else:
            self.lbl_v.configure(text="--.--V")
            self.lbl_i.configure(text="--.--A")
            self.lbl_p.configure(text="--.--W")

        self._draw_graph()
        self.root.after(150, self.refresh)

    def _speed(self, direction):
        # direction -1 = mais rapido (janela menor), +1 = mais lento
        steps = [5.0, 10.0, 15.0, 20.0, 30.0, 45.0, 60.0, 90.0, 120.0]
        idx = min(range(len(steps)),
                  key=lambda k: abs(steps[k] - self.graph_window))
        idx = max(0, min(len(steps) - 1, idx + direction))
        self.graph_window = steps[idx]
        self.lbl_speed.configure(text=f"{self.graph_window:.0f}s")

    def _draw_graph(self):
        c = self.canvas
        c.delete("all")
        w = c.winfo_width()
        h = c.winfo_height()
        if w < 60 or h < 60 or len(self.history) < 2:
            return
        # grade
        for k in range(1, 4):
            y = h * k / 4
            c.create_line(0, y, w, y, fill="#1f2937")
        now = time.time()
        visible = [x for x in self.history
                   if now - x[0] <= self.graph_window]
        if len(visible) < 2:
            return
        vmax = max(15.0, max(x[1] for x in visible) * 1.15)
        imax = max(5.0, max(x[2] for x in visible) * 1.15)
        c.create_text(6, 6, anchor="nw", fill=GREEN_V,
                      font=("Segoe UI", 11, "bold"),
                      text=f"V max {vmax:.0f}")
        c.create_text(w - 6, 6, anchor="ne", fill=CYAN,
                      font=("Segoe UI", 11, "bold"),
                      text=f"A max {imax:.0f}")
        for idx, scale, color in ((1, vmax, GREEN_V), (2, imax, CYAN)):
            pts = []
            for t, vv, ii in visible:
                x = w - (now - t) / self.graph_window * w
                val = vv if idx == 1 else ii
                y = h - 8 - (val / scale) * (h - 30)
                pts.extend([x, y])
            if len(pts) >= 4:
                c.create_line(*pts, fill=color, width=3, smooth=True)


def main():
    demo = "--demo" in sys.argv
    state = SupplyState()
    worker = demo_worker if demo else network_worker
    threading.Thread(target=worker, args=(state,), daemon=True).start()
    root = tk.Tk()
    App(root, state)
    root.mainloop()


if __name__ == "__main__":
    main()
