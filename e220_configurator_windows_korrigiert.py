#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
E220-900T22D Configurator für Windows (korrigierte LBT-Bitbelegung)
Benötigt: pyserial  ->  py -m pip install pyserial

WICHTIG:
- E220 in Konfigurationsmodus: M0 = 3,3 V und M1 = 3,3 V.
- UART-Adapter mit 3,3-V-Logik verwenden; TX/RX gekreuzt verbinden.
- Das Modul im Konfigurationsmodus kommuniziert laut EBYTE-Handbuch mit 9600, 8N1.
- Unterstützt das Registerlayout des E220-900T22D (Register 00h bis 05h).
- LBT liegt in REG3 auf Bit 4 (Maske 0x10), nicht Bit 3 (0x08).
- Vor dem Schreiben werden die sechs bearbeiteten Register gelesen. Andere Register,
  insbesondere optionale Verschlüsselungsregister, werden nicht verändert.
"""

import time
import tkinter as tk
from tkinter import ttk, messagebox
import serial
from serial.tools import list_ports

APP_TITLE = "E220-900T22D Configurator"
CONFIG_BAUD = 9600
REGISTER_COUNT = 6  # 00h..05h: ADDH, ADDL, REG0, REG1, REG2, REG3


def read_exact(ser, count, timeout=1.5):
    """Liest bis count Bytes ein oder wirft bei Timeout einen Fehler."""
    old_timeout = ser.timeout
    ser.timeout = 0.15
    data = bytearray()
    deadline = __import__("time").monotonic() + timeout
    try:
        while len(data) < count and __import__("time").monotonic() < deadline:
            chunk = ser.read(count - len(data))
            if chunk:
                data.extend(chunk)
        if len(data) != count:
            raise TimeoutError(
                f"Zeitüberschreitung: {count} Antwort-Bytes erwartet, "
                f"aber nur {len(data)} empfangen ({data.hex(' ').upper() or 'keine Daten'})."
            )
        return bytes(data)
    finally:
        ser.timeout = old_timeout


def request_registers(ser):
    """Liest Register 00h bis 05h: C1 00 06."""
    ser.reset_input_buffer()
    ser.write(bytes([0xC1, 0x00, REGISTER_COUNT]))
    ser.flush()
    response = read_exact(ser, 3 + REGISTER_COUNT)
    if response[:3] != bytes([0xC1, 0x00, REGISTER_COUNT]):
        raise RuntimeError(
            "Unerwartete Antwort beim Lesen: " + response.hex(" ").upper()
        )
    return list(response[3:])


def write_registers(ser, regs):
    """Schreibt Register 00h bis 05h dauerhaft: C0 00 06 + 6 Bytes."""
    if len(regs) != REGISTER_COUNT:
        raise ValueError("Es müssen genau sechs Registerwerte vorliegen.")
    command = bytes([0xC0, 0x00, REGISTER_COUNT] + regs)
    ser.reset_input_buffer()
    ser.write(command)
    ser.flush()
    response = read_exact(ser, 3 + REGISTER_COUNT, timeout=2.0)
    expected_header = bytes([0xC1, 0x00, REGISTER_COUNT])
    if response[:3] != expected_header:
        raise RuntimeError(
            "Unerwartete Schreibantwort: " + response.hex(" ").upper()
        )
    if list(response[3:]) != regs:
        raise RuntimeError(
            "Das Modul hat andere Werte zurückgemeldet.\n"
            f"Gesendet: {bytes(regs).hex(' ').upper()}\n"
            f"Antwort:  {response[3:].hex(' ').upper()}"
        )


class E220Configurator:
    def __init__(self, root):
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("760x700")
        self.root.minsize(700, 640)
        self.ser = None
        self.busy = False

        self.port_var = tk.StringVar()
        self.status_var = tk.StringVar(value="Nicht verbunden")
        self.address_var = tk.StringVar(value="0003")
        self.channel_var = tk.StringVar(value="18")
        self.uart_var = tk.StringVar(value="9600")
        self.parity_var = tk.StringVar(value="8N1")
        self.air_var = tk.StringVar(value="2.4 kbps")
        self.packet_var = tk.StringVar(value="200 Byte")
        self.noise_rssi_var = tk.BooleanVar(value=False)
        self.power_var = tk.StringVar(value="22 dBm")
        self.append_rssi_var = tk.BooleanVar(value=False)
        self.transmission_var = tk.StringVar(value="Transparent")
        self.lbt_var = tk.BooleanVar(value=False)
        self.wor_var = tk.StringVar(value="2000 ms")
        self.raw_var = tk.StringVar(value="Noch keine Register gelesen.")

        self._build_ui()
        self.refresh_ports()
        self._set_controls_connected(False)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def _build_ui(self):
        outer = ttk.Frame(self.root, padding=12)
        outer.pack(fill="both", expand=True)

        ttk.Label(outer, text=APP_TITLE, font=("Segoe UI", 16, "bold")).pack(anchor="w")
        ttk.Label(
            outer,
            text="Konfiguration über USB-zu-Seriell-Adapter · EBYTE E220-900T22D",
        ).pack(anchor="w", pady=(0, 12))

        conn = ttk.LabelFrame(outer, text="Serielle Verbindung", padding=10)
        conn.pack(fill="x", pady=(0, 10))
        ttk.Label(conn, text="COM-Port:").grid(row=0, column=0, sticky="w")
        self.port_combo = ttk.Combobox(
            conn, textvariable=self.port_var, state="readonly", width=18
        )
        self.port_combo.grid(row=0, column=1, sticky="w", padx=(8, 8))
        self.refresh_btn = ttk.Button(conn, text="Ports aktualisieren", command=self.refresh_ports)
        self.refresh_btn.grid(row=0, column=2, padx=(0, 8))
        self.connect_btn = ttk.Button(conn, text="Verbinden", command=self.toggle_connection)
        self.connect_btn.grid(row=0, column=3, padx=(0, 8))
        self.status_label = ttk.Label(conn, textvariable=self.status_var)
        self.status_label.grid(row=1, column=0, columnspan=4, sticky="w", pady=(8, 0))
        conn.columnconfigure(4, weight=1)

        actions = ttk.Frame(outer)
        actions.pack(fill="x", pady=(0, 10))
        self.read_btn = ttk.Button(actions, text="Vom Modul lesen", command=self.read_config)
        self.read_btn.pack(side="left")
        self.write_btn = ttk.Button(actions, text="Konfiguration dauerhaft schreiben", command=self.write_config)
        self.write_btn.pack(side="left", padx=8)
        self.defaults_btn = ttk.Button(actions, text="Beispielwerte laden", command=self.load_example)
        self.defaults_btn.pack(side="left")

        fields = ttk.LabelFrame(outer, text="Konfigurationsparameter", padding=10)
        fields.pack(fill="both", expand=True)
        fields.columnconfigure(1, weight=1)
        fields.columnconfigure(3, weight=1)

        self._entry(fields, "Moduladresse (Hex, 0000–FFFF):", self.address_var, 0, 0)
        self._entry(fields, "Kanal (0–80):", self.channel_var, 0, 2)

        self._combo(fields, "UART-Baudrate:", self.uart_var,
                    ["1200", "2400", "4800", "9600", "19200", "38400", "57600", "115200"], 1, 0)
        self._combo(fields, "UART-Parität:", self.parity_var, ["8N1", "8O1", "8E1"], 1, 2)

        self._combo(fields, "Luftdatenrate:", self.air_var,
                    ["0.3 kbps", "1.2 kbps", "2.4 kbps", "4.8 kbps",
                     "9.6 kbps", "19.2 kbps", "38.4 kbps", "62.5 kbps"], 2, 0)
        self._combo(fields, "Sendeleistung:", self.power_var,
                    ["22 dBm", "17 dBm", "13 dBm", "10 dBm"], 2, 2)

        self._combo(fields, "Subpaketgröße:", self.packet_var,
                    ["200 Byte", "128 Byte", "64 Byte", "32 Byte"], 3, 0)
        self._combo(fields, "WOR-Periode:", self.wor_var,
                    ["500 ms", "1000 ms", "1500 ms", "2000 ms",
                     "2500 ms", "3000 ms", "3500 ms", "4000 ms"], 3, 2)

        ttk.Checkbutton(fields, text="Umgebungs-RSSI aktivieren",
                        variable=self.noise_rssi_var).grid(row=4, column=0, columnspan=2, sticky="w", pady=7)
        ttk.Checkbutton(fields, text="RSSI-Byte an empfangene Daten anhängen",
                        variable=self.append_rssi_var).grid(row=4, column=2, columnspan=2, sticky="w", pady=7)

        ttk.Label(fields, text="Übertragungsmodus:").grid(row=5, column=0, sticky="w", pady=5)
        self.trans_combo = ttk.Combobox(fields, textvariable=self.transmission_var,
                                        values=["Transparent", "Fest adressiert"],
                                        state="readonly", width=18)
        self.trans_combo.grid(row=5, column=1, sticky="ew", padx=(8, 18), pady=5)
        ttk.Checkbutton(fields, text="LBT aktivieren", variable=self.lbt_var).grid(
            row=5, column=2, columnspan=2, sticky="w", pady=5
        )

        ttk.Label(
            fields,
            text="Hinweis: Die Frequenz ergibt sich aus 850,125 MHz + Kanal × 1 MHz.",
            foreground="#555555",
        ).grid(row=6, column=0, columnspan=4, sticky="w", pady=(10, 0))

        bottom = ttk.LabelFrame(outer, text="Kommunikation / Register", padding=8)
        bottom.pack(fill="x", pady=(10, 0))
        ttk.Label(bottom, textvariable=self.raw_var, wraplength=700).pack(anchor="w")

        self.log = tk.Text(outer, height=5, wrap="word", state="disabled")
        self.log.pack(fill="x", pady=(8, 0))
        self._log("Bereit. Erst verbinden und anschließend die aktuelle Konfiguration lesen.")

    def _entry(self, parent, label, variable, row, col):
        ttk.Label(parent, text=label).grid(row=row, column=col, sticky="w", pady=5)
        entry = ttk.Entry(parent, textvariable=variable, width=18)
        entry.grid(row=row, column=col + 1, sticky="ew", padx=(8, 18), pady=5)
        if not hasattr(self, "entries"):
            self.entries = []
        self.entries.append(entry)

    def _combo(self, parent, label, variable, values, row, col):
        ttk.Label(parent, text=label).grid(row=row, column=col, sticky="w", pady=5)
        combo = ttk.Combobox(parent, textvariable=variable, values=values,
                             state="readonly", width=18)
        combo.grid(row=row, column=col + 1, sticky="ew", padx=(8, 18), pady=5)
        if not hasattr(self, "combos"):
            self.combos = []
        self.combos.append(combo)

    def _set_controls_connected(self, connected):
        self.read_btn.configure(state="normal" if connected else "disabled")
        self.write_btn.configure(state="normal" if connected else "disabled")
        self.defaults_btn.configure(state="normal" if connected else "disabled")
        self.port_combo.configure(state="disabled" if connected else "readonly")
        self.refresh_btn.configure(state="disabled" if connected else "normal")
        for widget in getattr(self, "entries", []):
            widget.configure(state="normal" if connected else "disabled")
        for widget in getattr(self, "combos", []):
            widget.configure(state="readonly" if connected else "disabled")
        for child in self.root.winfo_children():
            pass
        self.connect_btn.configure(text="Trennen" if connected else "Verbinden")

    def refresh_ports(self):
        ports = list(list_ports.comports())
        names = [p.device for p in ports]
        current = self.port_var.get()
        self.port_combo["values"] = names
        if current in names:
            self.port_var.set(current)
        elif names:
            self.port_var.set(names[0])
        else:
            self.port_var.set("")
        details = ", ".join(f"{p.device} ({p.description})" for p in ports)
        self._log("COM-Ports aktualisiert: " + (details if details else "keine Ports gefunden"))
        if not names:
            self.status_var.set("Kein COM-Port gefunden")

    def toggle_connection(self):
        if self.ser and self.ser.is_open:
            try:
                self.ser.close()
            except Exception as exc:
                self._log(f"Fehler beim Schließen: {exc}")
            self.ser = None
            self.status_var.set("Nicht verbunden")
            self.status_label.configure(foreground="")
            self._set_controls_connected(False)
            self._log("Serielle Verbindung getrennt.")
            return

        port = self.port_var.get().strip()
        if not port:
            messagebox.showwarning("Kein COM-Port", "Bitte einen verfügbaren COM-Port auswählen.")
            return
        try:
            self.ser = serial.Serial(
                port=port,
                baudrate=CONFIG_BAUD,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=0.2,
                write_timeout=1.0,
            )
            self.ser.reset_input_buffer()
            self.ser.reset_output_buffer()
            self.status_var.set(f"Verbunden: {port} · Konfigurations-UART 9600, 8N1")
            self.status_label.configure(foreground="green")
            self._set_controls_connected(True)
            self._log(f"Verbunden mit {port} (9600, 8N1).")
        except Exception as exc:
            self.ser = None
            messagebox.showerror("Verbindung fehlgeschlagen", f"{port} konnte nicht geöffnet werden:\n\n{exc}")
            self._log(f"Verbindungsfehler auf {port}: {exc}")

    def _ensure_connected(self):
        if not self.ser or not self.ser.is_open:
            raise RuntimeError("Es besteht keine serielle Verbindung.")

    def _log(self, text):
        if hasattr(self, "log"):
            self.log.configure(state="normal")
            self.log.insert("end", text + "\n")
            self.log.see("end")
            self.log.configure(state="disabled")

    @staticmethod
    def decode_registers(regs):
        addh, addl, reg0, reg1, channel, reg3 = regs
        uart_rates = [1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200]
        parity_names = ["8N1", "8O1", "8E1", "8N1"]
        air_rates = ["0.3 kbps", "1.2 kbps", "2.4 kbps", "4.8 kbps",
                     "9.6 kbps", "19.2 kbps", "38.4 kbps", "62.5 kbps"]
        packets = ["200 Byte", "128 Byte", "64 Byte", "32 Byte"]
        powers = ["22 dBm", "17 dBm", "13 dBm", "10 dBm"]
        wor_periods = ["500 ms", "1000 ms", "1500 ms", "2000 ms",
                       "2500 ms", "3000 ms", "3500 ms", "4000 ms"]
        return {
            "address": f"{(addh << 8) | addl:04X}",
            "uart": str(uart_rates[(reg0 >> 5) & 0x07]),
            "parity": parity_names[(reg0 >> 3) & 0x03],
            "air": air_rates[reg0 & 0x07],
            "packet": packets[(reg1 >> 6) & 0x03],
            "noise_rssi": bool(reg1 & 0x20),
            "power": powers[reg1 & 0x03],
            "channel": str(channel),
            "append_rssi": bool(reg3 & 0x80),
            "transmission": "Fest adressiert" if (reg3 & 0x40) else "Transparent",
            "lbt": bool(reg3 & 0x10),
            "wor": wor_periods[reg3 & 0x07],
        }

    def apply_registers(self, regs):
        values = self.decode_registers(regs)
        self.address_var.set(values["address"])
        self.channel_var.set(values["channel"])
        self.uart_var.set(values["uart"])
        self.parity_var.set(values["parity"])
        self.air_var.set(values["air"])
        self.packet_var.set(values["packet"])
        self.noise_rssi_var.set(values["noise_rssi"])
        self.power_var.set(values["power"])
        self.append_rssi_var.set(values["append_rssi"])
        self.transmission_var.set(values["transmission"])
        self.lbt_var.set(values["lbt"])
        self.wor_var.set(values["wor"])
        self.raw_var.set("Register 00h–05h: " + " ".join(f"{v:02X}" for v in regs))
        freq = 850.125 + int(values["channel"]) * 1.0
        self._log(f"Register gelesen: {' '.join(f'{v:02X}' for v in regs)} · Kanal {values['channel']} = {freq:.3f} MHz")

    def read_config(self):
        try:
            self._ensure_connected()
            regs = request_registers(self.ser)
            self.apply_registers(regs)
        except Exception as exc:
            messagebox.showerror("Lesefehler", str(exc))
            self._log(f"Lesefehler: {exc}")

    def collect_registers(self):
        try:
            address_text = self.address_var.get().strip().replace("0x", "").replace("0X", "")
            address = int(address_text, 16)
            if not 0 <= address <= 0xFFFF:
                raise ValueError("Die Moduladresse muss zwischen 0000 und FFFF liegen.")
            channel = int(self.channel_var.get())
            if not 0 <= channel <= 80:
                raise ValueError("Der Kanal muss zwischen 0 und 80 liegen.")

            uart_codes = {"1200": 0, "2400": 1, "4800": 2, "9600": 3,
                          "19200": 4, "38400": 5, "57600": 6, "115200": 7}
            parity_codes = {"8N1": 0, "8O1": 1, "8E1": 2}
            air_codes = {"0.3 kbps": 0, "1.2 kbps": 1, "2.4 kbps": 2,
                         "4.8 kbps": 3, "9.6 kbps": 4, "19.2 kbps": 5,
                         "38.4 kbps": 6, "62.5 kbps": 7}
            packet_codes = {"200 Byte": 0, "128 Byte": 1, "64 Byte": 2, "32 Byte": 3}
            power_codes = {"22 dBm": 0, "17 dBm": 1, "13 dBm": 2, "10 dBm": 3}
            wor_codes = {"500 ms": 0, "1000 ms": 1, "1500 ms": 2, "2000 ms": 3,
                         "2500 ms": 4, "3000 ms": 5, "3500 ms": 6, "4000 ms": 7}

            reg0 = (uart_codes[self.uart_var.get()] << 5) | (parity_codes[self.parity_var.get()] << 3) | air_codes[self.air_var.get()]
            reg1 = (packet_codes[self.packet_var.get()] << 6) | (0x20 if self.noise_rssi_var.get() else 0) | power_codes[self.power_var.get()]
            reg3 = (0x80 if self.append_rssi_var.get() else 0)
            if self.transmission_var.get() == "Fest adressiert":
                reg3 |= 0x40
            if self.lbt_var.get():
                reg3 |= 0x10
            reg3 |= wor_codes[self.wor_var.get()]
            return [(address >> 8) & 0xFF, address & 0xFF, reg0, reg1, channel, reg3]
        except (ValueError, KeyError) as exc:
            raise ValueError(f"Bitte Eingaben prüfen: {exc}") from exc

    def load_example(self):
        self.address_var.set("0003")
        self.channel_var.set("18")
        self.uart_var.set("9600")
        self.parity_var.set("8N1")
        self.air_var.set("2.4 kbps")
        self.packet_var.set("200 Byte")
        self.noise_rssi_var.set(False)
        self.power_var.set("22 dBm")
        self.append_rssi_var.set(False)
        self.transmission_var.set("Transparent")
        self.lbt_var.set(False)
        self.wor_var.set("2000 ms")
        self._log("Beispielwerte geladen. Noch nicht ins Modul geschrieben.")

    def write_config(self):
        try:
            self._ensure_connected()
            new_regs = self.collect_registers()
            freq = 850.125 + new_regs[4]
            confirm = messagebox.askyesno(
                "Konfiguration dauerhaft schreiben?",
                "Diese Werte werden dauerhaft im E220 gespeichert:\n\n"
                f"Adresse: {(new_regs[0] << 8) | new_regs[1]:04X}\n"
                f"Kanal: {new_regs[4]} ({freq:.3f} MHz)\n"
                f"Register 00h–05h: {' '.join(f'{v:02X}' for v in new_regs)}\n\n"
                "Die Funkverbindung ist während M0=M1=HIGH nicht aktiv.\n\n"
                "Jetzt schreiben und anschließend zurücklesen?"
            )
            if not confirm:
                return

            # Vor dem Schreiben zuerst lesen, damit ein falscher Modul-/Protokolltyp auffällt.
            old_regs = request_registers(self.ser)
            self._log(f"Vorherige Register: {' '.join(f'{v:02X}' for v in old_regs)}")
            write_registers(self.ser, new_regs)
            self._log(f"Schreibbefehl bestätigt: {' '.join(f'{v:02X}' for v in new_regs)}")

            # Kurze Pause, damit das Modul den Schreibvorgang sicher abgeschlossen hat.
            time.sleep(0.15)

            # Read-back verification: nicht nur die Antwort auf C0 vertrauen.
            verified = request_registers(self.ser)
            if verified != new_regs:
                self.apply_registers(verified)
                raise RuntimeError(
                    "Rücklesen stimmt nicht mit den gewünschten Werten überein.\n"
                    f"Gewünscht: {' '.join(f'{v:02X}' for v in new_regs)}\n"
                    f"Gelesen:   {' '.join(f'{v:02X}' for v in verified)}"
                )
            self.apply_registers(verified)
            messagebox.showinfo(
                "Erfolgreich",
                "Konfiguration wurde geschrieben und durch Rücklesen bestätigt.\n\n"
                "Für den normalen Betrieb M0 und M1 wieder auf LOW setzen."
            )
            self._log("Schreiben und Rücklesen erfolgreich.")
        except Exception as exc:
            messagebox.showerror("Schreibfehler", str(exc))
            self._log(f"Schreibfehler: {exc}")

    def on_close(self):
        try:
            if self.ser and self.ser.is_open:
                self.ser.close()
        except Exception:
            pass
        self.root.destroy()


def main():
    root = tk.Tk()
    try:
        style = ttk.Style()
        if "vista" in style.theme_names():
            style.theme_use("vista")
    except Exception:
        pass
    E220Configurator(root)
    root.mainloop()


if __name__ == "__main__":
    main()
