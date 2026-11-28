
#!/usr/bin/env python3
# E220 Serial Monitor
# Installation: py -m pip install pyserial
# Start:        py e220_serial_monitor.py

import datetime
import queue
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk, messagebox

try:
    import serial
    from serial.tools import list_ports
except ImportError:
    serial = None
    list_ports = None


APP_TITLE = "E220 Serial Monitor"
MAX_PAYLOAD_BYTES = 200
DEFAULT_BAUD = 9600
DEFAULT_GAP_MS = 150

LOG_FILE = Path(__file__).resolve().with_name("e220_serial.log")


def timestamp():
    return datetime.datetime.now().strftime(
        "[[%d.%m.%Y - %H:%M:%S.%f]]"
    )[:-3] + "]]"


def ascii_view(data):
    return "".join(
        chr(b) if 32 <= b <= 126 else "."
        for b in data
    )


def parse_payload(text):
    # HEX-Modus: hex: 01 02 FF 0D 0A
    if text.lower().startswith("hex:"):
        raw_hex = text[4:].strip()
        try:
            data = bytes.fromhex(raw_hex)
        except ValueError:
            raise ValueError(
                "Ungültige HEX-Daten. Beispiel: hex: 01 02 FF"
            )
    else:
        data = text.encode("utf-8")

    if not data:
        raise ValueError("Die Payload ist leer.")

    if len(data) > MAX_PAYLOAD_BYTES:
        raise ValueError(
            f"Payload zu lang: {len(data)} Byte. "
            f"Erlaubt sind maximal {MAX_PAYLOAD_BYTES} Byte."
        )

    return data


class E220Monitor:
    def __init__(self, root):
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("1000x700")
        self.root.minsize(720, 500)

        self.ser = None
        self.reader_thread = None
        self.stop_event = threading.Event()
        self.rx_queue = queue.Queue()
        self.write_lock = threading.Lock()
        self.log_lock = threading.Lock()

        self.rx_bytes = 0
        self.tx_bytes = 0

        self.port_var = tk.StringVar()
        self.baud_var = tk.StringVar(value=str(DEFAULT_BAUD))
        self.gap_var = tk.StringVar(value=str(DEFAULT_GAP_MS))
        self.status_var = tk.StringVar(value="Getrennt")
        self.payload_var = tk.StringVar()
        self.hex_var = tk.BooleanVar(value=True)
        self.auto_scroll_var = tk.BooleanVar(value=True)
        self.counter_var = tk.StringVar(
            value="RX: 0 Byte | TX: 0 Byte"
        )

        self.build_ui()
        self.refresh_ports()

        if serial is None:
            self.write_display(
                "FEHLER: pyserial fehlt.\n"
                "Installation: py -m pip install pyserial\n",
                "error"
            )
            self.connect_btn.configure(state="disabled")
            self.refresh_btn.configure(state="disabled")

        self.root.after(40, self.process_queue)
        self.root.protocol("WM_DELETE_WINDOW", self.close)

    def build_ui(self):
        main = ttk.Frame(self.root, padding=10)
        main.pack(fill="both", expand=True)

        # Verbindung
        conn = ttk.LabelFrame(main, text="Verbindung", padding=8)
        conn.pack(fill="x")

        ttk.Label(conn, text="COM-Port").grid(
            row=0, column=0, padx=4, pady=4
        )

        self.port_combo = ttk.Combobox(
            conn, textvariable=self.port_var,
            width=12, state="readonly"
        )
        self.port_combo.grid(row=0, column=1, padx=4)

        self.refresh_btn = ttk.Button(
            conn, text="Aktualisieren",
            command=self.refresh_ports
        )
        self.refresh_btn.grid(row=0, column=2, padx=4)

        ttk.Label(conn, text="Baudrate").grid(
            row=0, column=3, padx=4
        )

        self.baud_combo = ttk.Combobox(
            conn, textvariable=self.baud_var, width=9,
            values=(
                "1200", "2400", "4800", "9600",
                "19200", "38400", "57600", "115200"
            )
        )
        self.baud_combo.grid(row=0, column=4, padx=4)

        ttk.Label(conn, text="Paketpause (ms)").grid(
            row=0, column=5, padx=4
        )

        self.gap_entry = ttk.Entry(
            conn, textvariable=self.gap_var, width=7
        )
        self.gap_entry.grid(row=0, column=6, padx=4)

        self.connect_btn = ttk.Button(
            conn, text="Verbinden", command=self.connect
        )
        self.connect_btn.grid(row=0, column=7, padx=4)

        self.disconnect_btn = ttk.Button(
            conn, text="Trennen", command=self.disconnect,
            state="disabled"
        )
        self.disconnect_btn.grid(row=0, column=8, padx=4)

        status = ttk.Frame(main)
        status.pack(fill="x", pady=6)

        ttk.Label(
            status, textvariable=self.status_var
        ).pack(side="left")

        ttk.Label(
            status, textvariable=self.counter_var
        ).pack(side="left", padx=20)

        ttk.Checkbutton(
            status, text="HEX + ASCII",
            variable=self.hex_var
        ).pack(side="right")

        ttk.Checkbutton(
            status, text="Auto-Scroll",
            variable=self.auto_scroll_var
        ).pack(side="right", padx=10)

        # Empfangsanzeige
        frame = ttk.LabelFrame(
            main, text="UART-Rohdaten / Empfangsblöcke",
            padding=5
        )
        frame.pack(fill="both", expand=True)

        self.output = tk.Text(
            frame, wrap="none", state="disabled",
            font=("Consolas", 10),
            background="#101820", foreground="#e5edf5",
            insertbackground="white"
        )

        ys = ttk.Scrollbar(
            frame, orient="vertical",
            command=self.output.yview
        )
        xs = ttk.Scrollbar(
            frame, orient="horizontal",
            command=self.output.xview
        )

        self.output.configure(
            yscrollcommand=ys.set,
            xscrollcommand=xs.set
        )

        self.output.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")

        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)

        self.output.tag_configure("rx", foreground="#8ee6a1")
        self.output.tag_configure("tx", foreground="#8bc8ff")
        self.output.tag_configure("info", foreground="#d9c58b")
        self.output.tag_configure("error", foreground="#ff8585")

        # Sendezeile
        send = ttk.LabelFrame(
            main, text="Senden – maximal 200 Byte",
            padding=8
        )
        send.pack(fill="x", pady=(8, 0))

        self.payload_entry = ttk.Entry(
            send, textvariable=self.payload_var
        )
        self.payload_entry.grid(
            row=0, column=0, sticky="ew", padx=(0, 8)
        )
        self.payload_entry.bind(
            "<Return>", lambda _event: self.send()
        )

        self.send_btn = ttk.Button(
            send, text="Senden", command=self.send,
            state="disabled"
        )
        self.send_btn.grid(row=0, column=1, padx=4)

        ttk.Button(
            send, text="Anzeige löschen",
            command=self.clear_display
        ).grid(row=0, column=2, padx=4)

        send.columnconfigure(0, weight=1)

        ttk.Label(
            main,
            text=(
                "Text wird als UTF-8 gesendet. "
                "Rohbytes: hex: 01 02 FF 0D 0A\n"
                f"Logdatei: {LOG_FILE}"
            )
        ).pack(anchor="w", pady=(6, 0))

    def refresh_ports(self):
        if list_ports is None:
            return

        ports = sorted(
            [p.device for p in list_ports.comports()]
        )

        old = self.port_var.get()
        self.port_combo["values"] = ports

        if old in ports:
            self.port_var.set(old)
        elif ports:
            self.port_var.set(ports[0])
        else:
            self.port_var.set("")
            self.status_var.set("Kein COM-Port gefunden")

    def connect(self):
        if serial is None:
            return

        port = self.port_var.get()
        if not port:
            messagebox.showwarning(
                "COM-Port", "Bitte einen COM-Port auswählen."
            )
            return

        try:
            baud = int(self.baud_var.get())
            gap = int(self.gap_var.get())

            if baud <= 0:
                raise ValueError("Baudrate muss positiv sein.")

            if gap < 1 or gap > 60000:
                raise ValueError(
                    "Paketpause muss zwischen 1 und 60000 ms liegen."
                )

        except ValueError as exc:
            messagebox.showerror("Eingabefehler", str(exc))
            return

        try:
            self.ser = serial.Serial(
                port=port,
                baudrate=baud,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=0.02,
                write_timeout=2
            )

            self.stop_event.clear()

            self.reader_thread = threading.Thread(
                target=self.reader_loop,
                args=(self.ser, gap / 1000.0),
                daemon=True
            )
            self.reader_thread.start()

            self.status_var.set(
                f"Verbunden: {port} | {baud} Baud | "
                f"8N1 | Paketpause {gap} ms"
            )

            self.connect_btn.configure(state="disabled")
            self.disconnect_btn.configure(state="normal")
            self.send_btn.configure(state="normal")
            self.port_combo.configure(state="disabled")
            self.baud_combo.configure(state="disabled")
            self.gap_entry.configure(state="disabled")

            self.log_info(
                f"Verbunden mit {port}, {baud} Baud, "
                f"8N1, Paketpause {gap} ms"
            )

        except Exception as exc:
            self.ser = None
            messagebox.showerror(
                "Verbindung fehlgeschlagen", str(exc)
            )
            self.status_var.set("Verbindung fehlgeschlagen")

    def reader_loop(self, ser, gap_seconds):
        """
        Sammelt UART-Bytes. Nach gap_seconds ohne neue Bytes
        wird der aktuelle Puffer als RX-Block ausgegeben.
        """
        buffer = bytearray()
        last_rx = None

        while not self.stop_event.is_set():
            try:
                data = ser.read(4096)

                if data:
                    buffer.extend(data)
                    last_rx = time.monotonic()

                elif buffer and last_rx is not None:
                    if time.monotonic() - last_rx >= gap_seconds:
                        self.rx_queue.put(("rx", bytes(buffer)))
                        buffer.clear()
                        last_rx = None

            except Exception as exc:
                if not self.stop_event.is_set():
                    self.rx_queue.put(("error", str(exc)))
                break

        # Noch nicht abgeschlossene Daten beim Trennen nicht verlieren.
        if buffer:
            self.rx_queue.put(("rx", bytes(buffer)))

    def process_queue(self):
        try:
            while True:
                kind, value = self.rx_queue.get_nowait()

                if kind == "rx":
                    self.show_rx(value)

                elif kind == "error":
                    self.write_display(
                        f"{timestamp()} RX-FEHLER: {value}\n",
                        "error"
                    )
                    self.disconnect()

        except queue.Empty:
            pass

        if self.root.winfo_exists():
            self.root.after(40, self.process_queue)

    def show_rx(self, data):
        self.rx_bytes += len(data)
        self.update_counters()

        hex_data = data.hex(" ").upper()
        ascii_data = ascii_view(data)
        ts = timestamp()

        if self.hex_var.get():
            line = (
                f"{ts} << HEX: {hex_data} | "
                f"ASCII: {ascii_data} | "
                f"{len(data)} Byte\n"
            )
        else:
            line = f"{ts} << {ascii_data} ({len(data)} Byte)\n"

        self.write_display(line, "rx")
        self.write_log(
            f"{ts} << HEX: {hex_data} | "
            f"ASCII: {ascii_data} | {len(data)} Byte"
        )

    def send(self):
        ser = self.ser

        if ser is None or not ser.is_open:
            messagebox.showwarning(
                "Nicht verbunden", "Zuerst verbinden."
            )
            return

        try:
            payload = parse_payload(self.payload_var.get())
        except ValueError as exc:
            messagebox.showerror("Payload ungültig", str(exc))
            return

        try:
            with self.write_lock:
                ser.write(payload)
                ser.flush()

            self.tx_bytes += len(payload)
            self.update_counters()

            hex_data = payload.hex(" ").upper()
            ascii_data = ascii_view(payload)
            ts = timestamp()

            line = (
                f"{ts} >> HEX: {hex_data} | "
                f"ASCII: {ascii_data} | "
                f"{len(payload)} Byte\n"
            )

            self.write_display(line, "tx")
            self.write_log(line.rstrip("\n"))
            self.payload_var.set("")

        except Exception as exc:
            messagebox.showerror("Senden fehlgeschlagen", str(exc))
            self.write_display(
                f"{timestamp()} TX-FEHLER: {exc}\n", "error"
            )

    def update_counters(self):
        self.counter_var.set(
            f"RX: {self.rx_bytes} Byte | TX: {self.tx_bytes} Byte"
        )

    def write_display(self, text, tag="info"):
        self.output.configure(state="normal")
        self.output.insert("end", text, tag)

        if self.auto_scroll_var.get():
            self.output.see("end")

        self.output.configure(state="disabled")

    def write_log(self, line):
        try:
            with self.log_lock:
                with LOG_FILE.open(
                    "a", encoding="utf-8", newline="\n"
                ) as logfile:
                    logfile.write(line + "\n")
        except OSError as exc:
            self.write_display(
                f"{timestamp()} LOG-FEHLER: {exc}\n", "error"
            )

    def log_info(self, message):
        line = f"{timestamp()} -- {message}"
        self.write_display(line + "\n", "info")
        self.write_log(line)

    def clear_display(self):
        self.output.configure(state="normal")
        self.output.delete("1.0", "end")
        self.output.configure(state="disabled")

    def disconnect(self):
        self.stop_event.set()

        ser = self.ser
        self.ser = None

        if ser is not None:
            try:
                if ser.is_open:
                    ser.close()
            except Exception:
                pass

        self.connect_btn.configure(
            state="normal" if serial is not None else "disabled"
        )
        self.disconnect_btn.configure(state="disabled")
        self.send_btn.configure(state="disabled")
        self.port_combo.configure(state="readonly")
        self.baud_combo.configure(state="normal")
        self.gap_entry.configure(state="normal")

        self.status_var.set("Getrennt")
        self.write_display(
            f"{timestamp()} Verbindung getrennt\n", "info"
        )

    def close(self):
        self.disconnect()
        self.root.destroy()


def main():
    root = tk.Tk()
    E220Monitor(root)
    root.mainloop()


if __name__ == "__main__":
    main()
