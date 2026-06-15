#!/usr/bin/env python3
"""
DMI Decode GUI - Read, edit, and export SMBIOS data for KVM/QEMU VMs
Cross-platform: runs on Linux (reads dmidecode directly) or Windows (load file/paste).

Usage:
    python dmi_gui.py
    python dmi_gui.py /path/to/dmidecode_output.txt

Requirements: Python 3.7+, tkinter (bundled with Python)
"""

import tkinter as tk
from tkinter import ttk, filedialog, messagebox, scrolledtext, colorchooser
import tkinter.font as tkfont
import subprocess
import re
import json
import os
import sys
import uuid
import struct
from copy import deepcopy

PREFS_FILE = os.path.join(os.path.expanduser("~"), ".dmi_gui_prefs.json")

DEFAULT_PREFS = {
    "ui_font_size":       10,
    "mono_font_size":     10,
    "exported_color":     "#1a6b1a",
    "label_color":        "#333333",
    "dim_color":          "#888888",
    "field_bg":           "#f8f8f8",
    "text_bg":            "#ffffff",
    "text_fg":            "#000000",
    "window_geometry":    "1150x720",
}

# ---------------------------------------------------------------------------
# SMBIOS type definitions - fields and their libvirt/QEMU mapping names
# ---------------------------------------------------------------------------

SMBIOS_TYPES = {
    0: {
        "name": "BIOS Information",
        "libvirt_section": "bios",
        "fields": [
            ("Vendor",        "vendor",       "vendor"),
            ("Version",       "version",      "version"),
            ("Release Date",  "date",         "date"),
            ("BIOS Revision", "release",      "release"),
        ],
    },
    1: {
        "name": "System Information",
        "libvirt_section": "system",
        "fields": [
            ("Manufacturer",  "manufacturer", "manufacturer"),
            ("Product Name",  "product",      "product"),
            ("Version",       "version",      "version"),
            ("Serial Number", "serial",       "serial"),
            ("UUID",          "uuid",         "uuid"),
            ("SKU Number",    "sku",          "sku"),
            ("Family",        "family",       "family"),
        ],
    },
    2: {
        "name": "Base Board Information",
        "libvirt_section": "baseBoard",
        "fields": [
            ("Manufacturer",        "manufacturer", "manufacturer"),
            ("Product Name",        "product",      "product"),
            ("Version",             "version",      "version"),
            ("Serial Number",       "serial",       "serial"),
            ("Asset Tag",           "asset",        "asset"),
            ("Location In Chassis", "location",     "location"),
        ],
    },
    3: {
        "name": "Chassis Information",
        "libvirt_section": "chassis",
        "fields": [
            ("Manufacturer",  "manufacturer", "manufacturer"),
            ("Version",       "version",      "version"),
            ("Serial Number", "serial",       "serial"),
            ("Asset Tag",     "asset",        "asset"),
            ("SKU Number",    "sku",          "sku"),
        ],
    },
    4: {
        "name": "Processor Information",
        "libvirt_section": None,
        "fields": [
            ("Socket Designation", None, None),
            ("Manufacturer",       None, None),
            ("Version",            None, None),
            ("Max Speed",          None, None),
            ("Current Speed",      None, None),
            ("Core Count",         None, None),
            ("Thread Count",       None, None),
        ],
    },
    17: {
        "name": "Memory Device",
        "libvirt_section": None,
        "fields": [
            ("Size",          None, None),
            ("Form Factor",   None, None),
            ("Type",          None, None),
            ("Speed",         None, None),
            ("Manufacturer",  None, None),
            ("Serial Number", None, None),
            ("Part Number",   None, None),
        ],
    },
}

SKIP_VALUES = {"", "Not Specified", "Not Present", "Unknown", "None"}


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

def parse_dmidecode(text: str) -> list:
    """Parse dmidecode output into list of entry dicts."""
    entries = []
    current = None

    for line in text.splitlines():
        if line.startswith("Handle "):
            if current is not None:
                entries.append(current)
            m = re.match(r"Handle (0x[0-9A-Fa-f]+), DMI type (\d+),", line)
            if m:
                current = {
                    "handle": m.group(1),
                    "type": int(m.group(2)),
                    "name": None,
                    "data": {},
                    "_last_key": None,
                }
            else:
                current = None
        elif current is None:
            continue
        elif line.startswith("\t\t"):
            # Sub-item of previous key
            val = line.strip()
            key = current["_last_key"]
            if key:
                existing = current["data"].get(key)
                if isinstance(existing, list):
                    existing.append(val)
                elif existing is not None:
                    current["data"][key] = [existing, val]
        elif line.startswith("\t"):
            stripped = line.strip()
            if ":" in stripped:
                key, _, val = stripped.partition(":")
                key = key.strip()
                val = val.strip()
                current["data"][key] = val
                current["_last_key"] = key
            else:
                current["_last_key"] = stripped
        elif line.strip() and current["name"] is None:
            current["name"] = line.strip()

    if current is not None:
        entries.append(current)

    for e in entries:
        e.pop("_last_key", None)

    return entries


def group_by_type(entries: list) -> dict:
    result = {}
    for e in entries:
        result.setdefault(e["type"], []).append(e)
    return result


# ---------------------------------------------------------------------------
# Binary SMBIOS parser
# ---------------------------------------------------------------------------

_MEM_FORM_FACTOR = {
    0x01: "Other", 0x02: "Unknown", 0x03: "SIMM", 0x04: "SIP",
    0x05: "Chip",  0x06: "DIP",    0x07: "ZIP",  0x08: "Proprietary Card",
    0x09: "DIMM",  0x0A: "TSOP",   0x0B: "Row Of Chips", 0x0C: "RIMM",
    0x0D: "SODIMM",0x0E: "SRIMM",  0x0F: "FB-DIMM", 0x10: "Die",
}

_MEM_TYPE = {
    0x01: "Other",   0x02: "Unknown", 0x03: "DRAM",  0x04: "EDRAM",
    0x05: "VRAM",    0x06: "SRAM",    0x07: "RAM",   0x08: "ROM",
    0x09: "Flash",   0x0A: "EEPROM",  0x0F: "SDRAM", 0x12: "DDR",
    0x13: "DDR2",    0x18: "DDR3",    0x1B: "DDR4",  0x1C: "LPDDR",
    0x1D: "LPDDR2",  0x1E: "LPDDR3",  0x1F: "LPDDR4",0x23: "DDR5",
    0x24: "LPDDR5",
}

_CHASSIS_TYPE = {
    0x01: "Other",        0x02: "Unknown",         0x03: "Desktop",
    0x04: "Low Profile Desktop", 0x05: "Pizza Box", 0x06: "Mini Tower",
    0x07: "Tower",        0x08: "Portable",        0x09: "Laptop",
    0x0A: "Notebook",     0x0B: "Hand Held",       0x0C: "Docking Station",
    0x0D: "All In One",   0x0E: "Sub Notebook",    0x0F: "Space-saving",
    0x10: "Lunch Box",    0x11: "Main Server Chassis", 0x12: "Expansion Chassis",
    0x13: "Sub Chassis",  0x14: "Bus Expansion Chassis", 0x15: "Peripheral Chassis",
    0x16: "RAID Chassis", 0x17: "Rack Mount Chassis", 0x18: "Sealed-case PC",
    0x1A: "Tablet",       0x1B: "Convertible",     0x1C: "Detachable",
}


def _read_strings(data: bytes, base: int) -> list:
    """Return 1-indexed list of strings from SMBIOS unformatted section."""
    strings = [""]  # index 0 unused (SMBIOS strings are 1-indexed)
    i = base
    while i < len(data):
        end = i
        while end < len(data) and data[end] != 0:
            end += 1
        if end == i:
            # empty string = end of strings section
            break
        strings.append(data[i:end].decode("utf-8", errors="replace"))
        i = end + 1
    return strings


def _str_at(strings: list, idx: int) -> str:
    if 0 < idx < len(strings):
        return strings[idx]
    return ""


def _u8(data: bytes, off: int) -> int:
    return data[off] if off < len(data) else 0


def _u16(data: bytes, off: int) -> int:
    return struct.unpack_from("<H", data, off)[0] if off + 2 <= len(data) else 0


def _decode_type0(fmt: bytes, s: list) -> dict:
    d = {}
    d["Vendor"]       = _str_at(s, _u8(fmt, 0x04))
    d["Version"]      = _str_at(s, _u8(fmt, 0x05))
    d["Release Date"] = _str_at(s, _u8(fmt, 0x08))
    if len(fmt) >= 0x18:
        maj, minor = fmt[0x14], fmt[0x15]
        if maj != 0xFF:
            d["BIOS Revision"] = f"{maj}.{minor}"
    return d


def _decode_type1(fmt: bytes, s: list) -> dict:
    d = {}
    d["Manufacturer"]  = _str_at(s, _u8(fmt, 0x04))
    d["Product Name"]  = _str_at(s, _u8(fmt, 0x05))
    d["Version"]       = _str_at(s, _u8(fmt, 0x06))
    d["Serial Number"] = _str_at(s, _u8(fmt, 0x07))
    if len(fmt) >= 0x18:
        ub = fmt[0x08:0x18]
        if ub not in (b"\x00" * 16, b"\xff" * 16):
            # SMBIOS UUID: first three fields little-endian, last two big-endian
            p1 = struct.unpack_from("<I", ub, 0)[0]
            p2 = struct.unpack_from("<H", ub, 4)[0]
            p3 = struct.unpack_from("<H", ub, 6)[0]
            p4 = ub[8:10].hex().upper()
            p5 = ub[10:16].hex().upper()
            d["UUID"] = f"{p1:08X}-{p2:04X}-{p3:04X}-{p4}-{p5}"
        wakeup_map = {
            0x01: "Other", 0x02: "Unknown", 0x03: "APM Timer",
            0x04: "Modem Ring", 0x05: "LAN Remote", 0x06: "Power Switch",
            0x07: "PCI PME#", 0x08: "AC Power Restored",
        }
        d["Wake-up Type"] = wakeup_map.get(fmt[0x18], f"0x{fmt[0x18]:02X}")
    if len(fmt) >= 0x1B:
        d["SKU Number"] = _str_at(s, _u8(fmt, 0x19))
        d["Family"]     = _str_at(s, _u8(fmt, 0x1A))
    return d


def _decode_type2(fmt: bytes, s: list) -> dict:
    d = {}
    d["Manufacturer"]        = _str_at(s, _u8(fmt, 0x04))
    d["Product Name"]        = _str_at(s, _u8(fmt, 0x05))
    d["Version"]             = _str_at(s, _u8(fmt, 0x06))
    d["Serial Number"]       = _str_at(s, _u8(fmt, 0x07))
    if len(fmt) > 0x08:
        d["Asset Tag"]           = _str_at(s, _u8(fmt, 0x08))
    if len(fmt) > 0x0A:
        d["Location In Chassis"] = _str_at(s, _u8(fmt, 0x0A))
    board_types = {
        0x01: "Unknown", 0x02: "Other", 0x03: "Server Blade",
        0x04: "Connectivity Switch", 0x05: "System Management Module",
        0x06: "Processor Module", 0x07: "I/O Module", 0x08: "Memory Module",
        0x09: "Daughter Board", 0x0A: "Motherboard", 0x0B: "Processor+Memory Module",
        0x0C: "Processor+I/O Module", 0x0D: "Interconnect Board",
    }
    if len(fmt) > 0x0D:
        d["Type"] = board_types.get(fmt[0x0D], f"0x{fmt[0x0D]:02X}")
    return d


def _decode_type3(fmt: bytes, s: list) -> dict:
    d = {}
    d["Manufacturer"]  = _str_at(s, _u8(fmt, 0x04))
    chassis_type = _u8(fmt, 0x05) & 0x7F
    d["Type"]          = _CHASSIS_TYPE.get(chassis_type, f"0x{chassis_type:02X}")
    d["Version"]       = _str_at(s, _u8(fmt, 0x06))
    d["Serial Number"] = _str_at(s, _u8(fmt, 0x07))
    d["Asset Tag"]     = _str_at(s, _u8(fmt, 0x08))
    state_map = {0x01: "Other", 0x02: "Unknown", 0x03: "Safe",
                 0x04: "Warning", 0x05: "Critical", 0x06: "Non-recoverable"}
    if len(fmt) > 0x09:
        d["Boot-up State"]     = state_map.get(fmt[0x09], "Unknown")
        d["Power Supply State"]= state_map.get(fmt[0x0A], "Unknown")
        d["Thermal State"]     = state_map.get(fmt[0x0B], "Unknown")
    # SKU is after contained elements (variable offset) — skip for now
    return d


def _decode_type4(fmt: bytes, s: list) -> dict:
    d = {}
    d["Socket Designation"] = _str_at(s, _u8(fmt, 0x04))
    d["Manufacturer"]       = _str_at(s, _u8(fmt, 0x07))
    if len(fmt) > 0x10:
        d["Version"]        = _str_at(s, _u8(fmt, 0x10))
    if len(fmt) >= 0x16:
        d["Max Speed"]     = f"{_u16(fmt, 0x14)} MHz"
        d["Current Speed"] = f"{_u16(fmt, 0x16)} MHz"
    if len(fmt) > 0x23:
        cc = fmt[0x23]
        d["Core Count"]   = str(cc) if cc not in (0, 0xFF) else "Unknown"
    if len(fmt) > 0x25:
        tc = fmt[0x25]
        d["Thread Count"] = str(tc) if tc not in (0, 0xFF) else "Unknown"
    return d


def _decode_type17(fmt: bytes, s: list) -> dict:
    d = {}
    if len(fmt) >= 0x0E:
        raw_size = _u16(fmt, 0x0C)
        if raw_size == 0x7FFF and len(fmt) >= 0x20:
            ext = _u32(fmt, 0x1C)
            d["Size"] = f"{ext} MB"
        elif raw_size & 0x8000:
            d["Size"] = f"{raw_size & 0x7FFF} KB"
        elif raw_size:
            d["Size"] = f"{raw_size} MB"
        else:
            d["Size"] = "Not Present"
        d["Form Factor"] = _MEM_FORM_FACTOR.get(fmt[0x0E], f"0x{fmt[0x0E]:02X}")
    if len(fmt) > 0x10:
        d["Device Locator"] = _str_at(s, _u8(fmt, 0x10))
        d["Bank Locator"]   = _str_at(s, _u8(fmt, 0x11))
        d["Type"]           = _MEM_TYPE.get(fmt[0x12], f"0x{fmt[0x12]:02X}")
    if len(fmt) >= 0x17:
        spd = _u16(fmt, 0x15)
        d["Speed"] = f"{spd} MT/s" if spd else "Unknown"
    if len(fmt) > 0x17:
        d["Manufacturer"]  = _str_at(s, _u8(fmt, 0x17))
        d["Serial Number"] = _str_at(s, _u8(fmt, 0x18))
        d["Asset Tag"]     = _str_at(s, _u8(fmt, 0x19))
        d["Part Number"]   = _str_at(s, _u8(fmt, 0x1A))
    return d


def _u32(data: bytes, off: int) -> int:
    return struct.unpack_from("<I", data, off)[0] if off + 4 <= len(data) else 0


_TYPE_NAMES = {
    0: "BIOS Information",        1: "System Information",
    2: "Base Board Information",  3: "Chassis Information",
    4: "Processor Information",   5: "Memory Controller Information",
    6: "Memory Module Information", 7: "Cache Information",
    8: "Port Connector Information", 9: "System Slots",
    10: "On Board Devices Information", 11: "OEM Strings",
    12: "System Configuration Options", 13: "BIOS Language Information",
    14: "Group Associations",     15: "System Event Log",
    16: "Physical Memory Array",  17: "Memory Device",
    18: "Memory Error Information", 19: "Memory Array Mapped Address",
    20: "Memory Device Mapped Address", 21: "Built-in Pointing Device",
    22: "Portable Battery",       23: "System Reset",
    24: "Hardware Security",      25: "System Power Controls",
    26: "Voltage Probe",          27: "Cooling Device",
    28: "Temperature Probe",      29: "Electrical Current Probe",
    30: "Out-of-band Remote Access", 31: "Boot Integrity Services Entry Point",
    32: "System Boot Information", 38: "IPMI Device Information",
    39: "System Power Supply",    40: "Additional Information",
    41: "Onboard Devices Extended Information", 42: "Management Controller Host Interface",
    43: "TPM Device",
}

_DECODERS = {
    0: _decode_type0,
    1: _decode_type1,
    2: _decode_type2,
    3: _decode_type3,
    4: _decode_type4,
    17: _decode_type17,
}


def _parse_smbios_table(data: bytes) -> list:
    """Parse raw SMBIOS structure table bytes."""
    entries = []
    pos = 0

    while pos + 4 <= len(data):
        stype  = data[pos]
        length = data[pos + 1]
        handle = struct.unpack_from("<H", data, pos + 2)[0]

        if stype == 127:  # end-of-table marker
            break

        if length < 4 or pos + length > len(data):
            pos += 1
            continue

        fmt_section = data[pos: pos + length]

        # Walk the strings section (null-terminated strings, ends with \x00\x00)
        i = pos + length
        while i < len(data):
            if data[i] == 0:
                i += 1
                if i < len(data) and data[i] == 0:
                    i += 1
                    break
            else:
                while i < len(data) and data[i] != 0:
                    i += 1

        strings = _read_strings(data, pos + length)

        entry = {
            "type":   stype,
            "handle": f"0x{handle:04X}",
            "name":   _TYPE_NAMES.get(stype, f"Type {stype}"),
            "data":   {},
        }

        decoder = _DECODERS.get(stype)
        if decoder:
            try:
                entry["data"] = decoder(fmt_section, strings)
            except Exception:
                pass
        else:
            # Generic: dump string-index fields as numbered items
            for si, sv in enumerate(strings[1:], 1):
                if sv:
                    entry["data"][f"String {si}"] = sv

        entries.append(entry)
        pos = i

    return entries


def parse_smbios_bin(data: bytes) -> list:
    """
    Parse binary SMBIOS dump. Handles:
      - Raw structure table (no entry point)  e.g. /sys/firmware/dmi/tables/DMI
      - Full dump with _SM_ or _SM3_ entry point  e.g. dmidecode --dump-bin
    """
    table_start = 0

    if len(data) >= 5 and data[:5] == b"_SM3_":
        # SM3 entry point: length field at byte 6, spec-mandated 24 bytes
        ep_len = data[6] if (len(data) > 6 and data[6] >= 24) else 24
        table_start = ep_len
    elif len(data) >= 4 and data[:4] == b"_SM_":
        # SM2 entry point: length field at byte 5, spec-mandated 31 bytes
        ep_len = data[5] if (len(data) > 5 and data[5] >= 31) else 31
        table_start = ep_len

    return _parse_smbios_table(data[table_start:])


# ---------------------------------------------------------------------------
# Exporters
# ---------------------------------------------------------------------------

def _xml_escape(s: str) -> str:
    return (s.replace("&", "&amp;")
             .replace("<", "&lt;")
             .replace(">", "&gt;")
             .replace('"', "&quot;")
             .replace("'", "&apos;"))


def generate_libvirt_xml(entries_by_type: dict) -> str:
    lines = ["<sysinfo type='smbios'>"]

    exportable = [
        (0, "bios"),
        (1, "system"),
        (2, "baseBoard"),
        (3, "chassis"),
    ]

    for type_id, section_tag in exportable:
        if type_id not in entries_by_type:
            continue
        type_info = SMBIOS_TYPES.get(type_id, {})
        entry = entries_by_type[type_id][0]
        section_lines = []
        for (dmi_key, libvirt_name, _) in type_info.get("fields", []):
            if libvirt_name is None:
                continue
            val = entry["data"].get(dmi_key, "")
            if isinstance(val, list):
                val = val[0] if val else ""
            if val not in SKIP_VALUES:
                section_lines.append(
                    f"    <entry name='{libvirt_name}'>{_xml_escape(val)}</entry>"
                )
        if section_lines:
            lines.append(f"  <{section_tag}>")
            lines.extend(section_lines)
            lines.append(f"  </{section_tag}>")

    lines.append("</sysinfo>")
    lines.append("")
    lines.append("<!-- Add inside your <os> element: -->")
    lines.append("<!-- <smbios mode='sysinfo'/> -->")
    return "\n".join(lines)


def generate_qemu_args(entries_by_type: dict) -> str:
    lines = []

    exportable = [
        (0,  "type=0"),
        (1,  "type=1"),
        (2,  "type=2"),
        (3,  "type=3"),
    ]

    for type_id, prefix in exportable:
        if type_id not in entries_by_type:
            continue
        type_info = SMBIOS_TYPES.get(type_id, {})
        entry = entries_by_type[type_id][0]
        parts = [prefix]
        for (dmi_key, _, qemu_name) in type_info.get("fields", []):
            if qemu_name is None:
                continue
            val = entry["data"].get(dmi_key, "")
            if isinstance(val, list):
                val = val[0] if val else ""
            if val not in SKIP_VALUES:
                val_esc = val.replace(",", ",,")
                parts.append(f"{qemu_name}={val_esc}")
        if len(parts) > 1:
            lines.append("-smbios " + ",".join(parts))

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Main GUI
# ---------------------------------------------------------------------------

class App:
    TREE_WIDTH = 230
    COL_LABEL_WIDTH = 26

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("DMI Decode GUI  —  SMBIOS Editor for KVM/QEMU")
        self.root.minsize(900, 580)

        self.entries: list = []
        self.entries_by_type: dict = {}
        self.field_vars: dict = {}   # type_id -> [entry_idx -> {field -> StringVar}]

        self._prefs = self._load_prefs()
        self._init_fonts()
        self._build_ui()
        self._apply_style()
        self.root.geometry(self._prefs["window_geometry"])
        self.root.bind("<Configure>", self._on_resize)
        self.root.after(50, self._apply_prefs)  # apply after tk fully initialises

    def _load_prefs(self) -> dict:
        prefs = dict(DEFAULT_PREFS)
        try:
            with open(PREFS_FILE, "r") as f:
                prefs.update(json.load(f))
        except (FileNotFoundError, json.JSONDecodeError):
            pass
        return prefs

    def _save_prefs(self):
        try:
            with open(PREFS_FILE, "w") as f:
                json.dump(self._prefs, f, indent=2)
        except OSError:
            pass

    def _on_resize(self, event):
        if event.widget is self.root:
            self._prefs["window_geometry"] = self.root.geometry()

    def _init_fonts(self):
        sz = self._prefs["ui_font_size"]
        self.ui_font     = tkfont.Font(family="TkDefaultFont", size=sz)
        self.mono_font   = tkfont.Font(family="Courier",        size=self._prefs["mono_font_size"])
        self.bold_font   = tkfont.Font(family="TkDefaultFont", size=sz + 1, weight="bold")
        self.italic_font = tkfont.Font(family="TkDefaultFont", size=max(7, sz - 1), slant="italic")

    @property
    def EXPORTED_COLOR(self): return self._prefs["exported_color"]
    @property
    def LABEL_COLOR(self):    return self._prefs["label_color"]
    @property
    def DIM_COLOR(self):      return self._prefs["dim_color"]

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self):
        self._build_menubar()

        # Top toolbar
        tb = ttk.Frame(self.root)
        tb.pack(fill=tk.X, padx=6, pady=(4, 0))
        ttk.Button(tb, text="Load Text",       command=self.load_file).pack(side=tk.LEFT, padx=2)
        ttk.Button(tb, text="Load .bin",       command=self.load_bin_file).pack(side=tk.LEFT, padx=2)
        ttk.Button(tb, text="Paste Output",    command=self.paste_dialog).pack(side=tk.LEFT, padx=2)
        if sys.platform != "win32":
            ttk.Button(tb, text="Run dmidecode", command=self.run_dmidecode).pack(side=tk.LEFT, padx=2)
        ttk.Separator(tb, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=6)
        ttk.Button(tb, text="Export libvirt XML", command=self.export_libvirt_file).pack(side=tk.LEFT, padx=2)
        ttk.Button(tb, text="Export QEMU args",   command=self.export_qemu_file).pack(side=tk.LEFT, padx=2)
        ttk.Button(tb, text="Apply to VM XML…",   command=self.apply_to_vm_xml).pack(side=tk.LEFT, padx=2)
        ttk.Separator(tb, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=6)
        ttk.Button(tb, text="Save Profile", command=self.save_profile).pack(side=tk.LEFT, padx=2)
        ttk.Button(tb, text="Load Profile", command=self.load_profile).pack(side=tk.LEFT, padx=2)

        # Main split
        pane = ttk.PanedWindow(self.root, orient=tk.HORIZONTAL)
        pane.pack(fill=tk.BOTH, expand=True, padx=6, pady=4)

        # --- Left: type list ---
        left = ttk.Frame(pane, width=self.TREE_WIDTH)
        pane.add(left, weight=0)
        ttk.Label(left, text="SMBIOS Types", font=("TkDefaultFont", 9, "bold")).pack(pady=(4, 2))
        self.type_list = tk.Listbox(left, font=("Courier", 9), activestyle="none",
                                     selectmode=tk.SINGLE, exportselection=False)
        sb = ttk.Scrollbar(left, orient=tk.VERTICAL, command=self.type_list.yview)
        self.type_list.configure(yscrollcommand=sb.set)
        self.type_list.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.type_list.bind("<<ListboxSelect>>", self.on_type_select)

        # --- Right: notebook ---
        right = ttk.Frame(pane)
        pane.add(right, weight=1)

        self.notebook = ttk.Notebook(right)
        self.notebook.pack(fill=tk.BOTH, expand=True)

        # Fields tab
        fields_tab = ttk.Frame(self.notebook)
        self.notebook.add(fields_tab, text="  Fields  ")
        self.fields_canvas = tk.Canvas(fields_tab, highlightthickness=0,
                                        bg=self._prefs["field_bg"])
        vscroll = ttk.Scrollbar(fields_tab, orient=tk.VERTICAL, command=self.fields_canvas.yview)
        self.fields_canvas.configure(yscrollcommand=vscroll.set)
        vscroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.fields_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.fields_inner = ttk.Frame(self.fields_canvas)
        self._cwin = self.fields_canvas.create_window((0, 0), window=self.fields_inner, anchor="nw")
        self.fields_inner.bind("<Configure>", lambda e: self.fields_canvas.configure(
            scrollregion=self.fields_canvas.bbox("all")))
        self.fields_canvas.bind("<Configure>", lambda e: self.fields_canvas.itemconfig(
            self._cwin, width=e.width))
        self.fields_canvas.bind("<MouseWheel>", lambda e: self.fields_canvas.yview_scroll(
            int(-1 * (e.delta / 120)), "units"))

        # Raw tab
        raw_tab = ttk.Frame(self.notebook)
        self.notebook.add(raw_tab, text="  Raw  ")
        self.raw_text = scrolledtext.ScrolledText(
            raw_tab, font=self.mono_font, state=tk.DISABLED,
            bg=self._prefs["text_bg"], fg=self._prefs["text_fg"])
        self.raw_text.pack(fill=tk.BOTH, expand=True)

        # Export preview tab
        preview_tab = ttk.Frame(self.notebook)
        self.notebook.add(preview_tab, text="  Export Preview  ")
        ptb = ttk.Frame(preview_tab)
        ptb.pack(fill=tk.X)
        ttk.Button(ptb, text="libvirt XML",   command=self._preview_libvirt).pack(side=tk.LEFT, padx=2, pady=2)
        ttk.Button(ptb, text="QEMU args",     command=self._preview_qemu).pack(side=tk.LEFT, padx=2, pady=2)
        ttk.Button(ptb, text="Copy",          command=self._copy_preview).pack(side=tk.RIGHT, padx=4, pady=2)
        self.preview_text = scrolledtext.ScrolledText(
            preview_tab, font=self.mono_font,
            bg=self._prefs["text_bg"], fg=self._prefs["text_fg"])
        self.preview_text.pack(fill=tk.BOTH, expand=True)

        # Status bar
        self.status_var = tk.StringVar(value="Ready. Load a dmidecode output file or paste the output.")
        ttk.Label(self.root, textvariable=self.status_var, relief=tk.SUNKEN,
                  anchor=tk.W, padding=(4, 1)).pack(fill=tk.X, side=tk.BOTTOM, padx=0)

    def _build_menubar(self):
        mb = tk.Menu(self.root)

        fm = tk.Menu(mb, tearoff=0)
        fm.add_command(label="Load dmidecode text…",  command=self.load_file)
        fm.add_command(label="Load SMBIOS binary (.bin)…", command=self.load_bin_file)
        fm.add_command(label="Paste dmidecode output…", command=self.paste_dialog)
        if sys.platform != "win32":
            fm.add_command(label="Run dmidecode (Linux)", command=self.run_dmidecode)
        fm.add_separator()
        fm.add_command(label="Save profile…", command=self.save_profile)
        fm.add_command(label="Load profile…", command=self.load_profile)
        fm.add_separator()
        fm.add_command(label="Exit", command=self.root.quit)
        mb.add_cascade(label="File", menu=fm)

        em = tk.Menu(mb, tearoff=0)
        em.add_command(label="Preview libvirt XML",   command=self._preview_libvirt)
        em.add_command(label="Preview QEMU args",     command=self._preview_qemu)
        em.add_separator()
        em.add_command(label="Export libvirt XML…",   command=self.export_libvirt_file)
        em.add_command(label="Export QEMU args…",     command=self.export_qemu_file)
        em.add_separator()
        em.add_command(label="Apply to VM XML…",      command=self.apply_to_vm_xml)
        mb.add_cascade(label="Export", menu=em)

        tm = tk.Menu(mb, tearoff=0)
        tm.add_command(label="Randomize Type 1 UUID",    command=self.randomize_uuid)
        tm.add_command(label="Randomize Type 1 Serial",  command=self.randomize_serial)
        tm.add_command(label="Randomize All Serials",     command=self.randomize_all_serials)
        mb.add_cascade(label="Tools", menu=tm)

        vm = tk.Menu(mb, tearoff=0)
        vm.add_command(label="Preferences…", command=self.open_prefs_dialog)
        mb.add_cascade(label="View", menu=vm)

        self.root.config(menu=mb)

    def _apply_style(self):
        s = ttk.Style()
        try:
            s.theme_use("clam")
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Data loading
    # ------------------------------------------------------------------

    def load_data(self, text: str):
        self.entries = parse_dmidecode(text)
        self.entries_by_type = group_by_type(self.entries)
        self._init_field_vars()
        self._populate_list()

        self.raw_text.config(state=tk.NORMAL)
        self.raw_text.delete("1.0", tk.END)
        self.raw_text.insert("1.0", text)
        self.raw_text.config(state=tk.DISABLED)

        self.status_var.set(
            f"Loaded {len(self.entries)} entries across "
            f"{len(self.entries_by_type)} DMI types."
        )
        if self.type_list.size():
            self.type_list.selection_set(0)
            self.type_list.event_generate("<<ListboxSelect>>")

    def _init_field_vars(self):
        self.field_vars = {}
        for type_id, entries in self.entries_by_type.items():
            self.field_vars[type_id] = []
            for idx, entry in enumerate(entries):
                vars_for_entry = {}
                for field, val in entry["data"].items():
                    if isinstance(val, list):
                        val = ", ".join(val)
                    var = tk.StringVar(value=val)
                    var.trace_add(
                        "write",
                        lambda *a, t=type_id, i=idx, f=field: self._sync_var(t, i, f),
                    )
                    vars_for_entry[field] = var
                self.field_vars[type_id].append(vars_for_entry)

    def _sync_var(self, type_id, entry_idx, field):
        try:
            val = self.field_vars[type_id][entry_idx][field].get()
            self.entries_by_type[type_id][entry_idx]["data"][field] = val
        except (KeyError, IndexError):
            pass

    def _populate_list(self):
        self.type_list.delete(0, tk.END)
        self._list_map = []   # maps listbox index -> (type_id, entry_idx)

        for type_id in sorted(self.entries_by_type.keys()):
            entries = self.entries_by_type[type_id]
            info = SMBIOS_TYPES.get(type_id)
            type_name = info["name"] if info else f"Type {type_id}"
            exportable = info and info.get("libvirt_section")

            if len(entries) == 1:
                tag = " *" if exportable else "  "
                label = f"{tag} [{type_id:2d}] {type_name}"
                self.type_list.insert(tk.END, label)
                self._list_map.append((type_id, 0))
                if exportable:
                    self.type_list.itemconfig(tk.END, fg="#005500")
            else:
                for i in range(len(entries)):
                    tag = " *" if exportable else "  "
                    label = f"{tag} [{type_id:2d}] {type_name} #{i+1}"
                    self.type_list.insert(tk.END, label)
                    self._list_map.append((type_id, i))
                    if exportable:
                        self.type_list.itemconfig(tk.END, fg="#005500")

    # ------------------------------------------------------------------
    # Field display
    # ------------------------------------------------------------------

    def on_type_select(self, _event=None):
        sel = self.type_list.curselection()
        if not sel:
            return
        type_id, entry_idx = self._list_map[sel[0]]
        self._render_fields(type_id, entry_idx)

    def _render_fields(self, type_id: int, entry_idx: int):
        for w in self.fields_inner.winfo_children():
            w.destroy()

        if type_id not in self.entries_by_type:
            return

        entry = self.entries_by_type[type_id][entry_idx]
        info = SMBIOS_TYPES.get(type_id)
        type_name = info["name"] if info else f"Type {type_id}"
        exportable = bool(info and info.get("libvirt_section"))

        # Header row
        hf = ttk.Frame(self.fields_inner)
        hf.grid(row=0, column=0, columnspan=3, sticky="ew", padx=10, pady=(8, 6))
        ttk.Label(hf, text=f"DMI Type {type_id}: {type_name}",
                  font=self.bold_font).pack(side=tk.LEFT)
        ttk.Label(hf, text=f"   {entry.get('handle','')}",
                  foreground=self.DIM_COLOR, font=self.ui_font).pack(side=tk.LEFT)
        if exportable:
            ttk.Label(hf, text="   [● exported to libvirt/QEMU]",
                      foreground=self.EXPORTED_COLOR, font=self.ui_font).pack(side=tk.LEFT)

        self.fields_inner.columnconfigure(1, weight=1)

        row = 1
        data = entry["data"]
        vars_map = (self.field_vars.get(type_id) or [{}])[entry_idx] if type_id in self.field_vars else {}

        # All known fields are editable; dot shows if they go into libvirt/QEMU export
        known = set()
        if info:
            for (dmi_key, libvirt_name, _qemu_name) in info.get("fields", []):
                known.add(dmi_key)
                val_str = data.get(dmi_key, "")
                if isinstance(val_str, list):
                    val_str = ", ".join(val_str)
                if dmi_key in vars_map:
                    var = vars_map[dmi_key]
                else:
                    var = tk.StringVar(value=val_str)
                    vars_map[dmi_key] = var
                exported = libvirt_name is not None
                self._field_row(row, dmi_key, var, editable=True, exported=exported)
                row += 1

        # Extra fields from data not in the known list (shown editable too, not exported)
        extra = [k for k in data if k not in known]
        if extra and known:
            ttk.Separator(self.fields_inner, orient=tk.HORIZONTAL).grid(
                row=row, column=0, columnspan=3, sticky="ew", padx=10, pady=4)
            row += 1
            ttk.Label(self.fields_inner, text="Additional fields (not exported):",
                      foreground=self.DIM_COLOR,
                      font=self.italic_font).grid(
                row=row, column=0, columnspan=3, sticky="w", padx=10)
            row += 1

        for k in extra:
            val = data.get(k, "")
            if isinstance(val, list):
                val = ", ".join(val)
            if k in vars_map:
                var = vars_map[k]
            else:
                var = tk.StringVar(value=val)
                vars_map[k] = var
            self._field_row(row, k, var, editable=True, exported=False)
            row += 1

        self.fields_canvas.yview_moveto(0)

    def _field_row(self, row: int, label: str, var: tk.StringVar,
                   editable: bool, exported: bool):
        lbl_fg = self.EXPORTED_COLOR if exported else self.LABEL_COLOR
        ttk.Label(self.fields_inner, text=label, width=self.COL_LABEL_WIDTH,
                  anchor="e", foreground=lbl_fg, font=self.ui_font).grid(
            row=row, column=0, sticky="e", padx=(10, 4), pady=2)

        e = ttk.Entry(self.fields_inner, textvariable=var, font=self.mono_font)
        e.grid(row=row, column=1, sticky="ew", padx=(0, 4), pady=2)

        dot = "●" if exported else " "
        ttk.Label(self.fields_inner, text=dot, foreground=self.EXPORTED_COLOR,
                  font=self.ui_font, width=2).grid(row=row, column=2, padx=(0, 10))

    # ------------------------------------------------------------------
    # File ops
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Preferences
    # ------------------------------------------------------------------

    def _apply_prefs(self):
        """Push current _prefs values into every widget in the app."""
        bg      = self._prefs["field_bg"]
        text_bg = self._prefs["text_bg"]
        text_fg = self._prefs["text_fg"]
        sel_bg  = "#3a7ebf"
        sel_fg  = "#ffffff"

        # Fonts (propagate automatically to all widgets using these font objects)
        self.ui_font.config(size=self._prefs["ui_font_size"])
        self.mono_font.config(size=self._prefs["mono_font_size"])
        self.bold_font.config(size=self._prefs["ui_font_size"] + 1)
        self.italic_font.config(size=max(7, self._prefs["ui_font_size"] - 1))

        # --- ttk Style: covers every ttk widget in one shot ---
        s = ttk.Style()
        s.configure(".",
                     background=bg, foreground=text_fg,
                     fieldbackground=text_bg,
                     troughcolor=bg, bordercolor=bg,
                     selectbackground=sel_bg, selectforeground=sel_fg)
        s.configure("TFrame",            background=bg)
        s.configure("TLabel",            background=bg, foreground=text_fg)
        s.configure("TLabelframe",       background=bg, foreground=text_fg)
        s.configure("TLabelframe.Label", background=bg, foreground=text_fg)
        s.configure("TEntry",            fieldbackground=text_bg, foreground=text_fg,
                                          insertcolor=text_fg)
        s.configure("TSpinbox",          fieldbackground=text_bg, foreground=text_fg,
                                          insertcolor=text_fg)
        s.configure("TButton",           background=bg, foreground=text_fg)
        s.map("TButton",
              background=[("active", text_bg), ("pressed", text_bg)],
              foreground=[("active", text_fg)])
        s.configure("TNotebook",         background=bg)
        s.configure("TNotebook.Tab",     background=bg, foreground=text_fg, padding=[8, 3])
        s.map("TNotebook.Tab",
              background=[("selected", text_bg), ("active", text_bg)],
              foreground=[("selected", text_fg), ("active", text_fg)])
        s.configure("TPanedwindow",      background=bg)
        s.configure("Sash",              sashrelief="flat", sashpad=2)
        s.configure("TSeparator",        background=bg)
        s.configure("TScrollbar",        background=bg, troughcolor=bg,
                                          arrowcolor=text_fg)
        s.configure("Vertical.TScrollbar",   background=bg, troughcolor=bg,
                                              arrowcolor=text_fg)
        s.configure("Horizontal.TScrollbar", background=bg, troughcolor=bg,
                                              arrowcolor=text_fg)
        s.configure("TMenubutton",       background=bg, foreground=text_fg)

        # --- root window and tk (non-ttk) widgets ---
        self.root.configure(bg=bg)
        self.fields_canvas.config(bg=bg)

        # Listbox (tk.Listbox, not ttk)
        self.type_list.config(bg=text_bg, fg=text_fg,
                               selectbackground=sel_bg, selectforeground=sel_fg)

        # ScrolledText = tk.Text + tk.Scrollbar internally
        for st in (self.raw_text, self.preview_text):
            st.config(bg=text_bg, fg=text_fg, insertbackground=text_fg,
                      selectbackground=sel_bg, selectforeground=sel_fg)
            # The internal scrollbar is a tk widget accessible via .vbar
            if hasattr(st, "vbar"):
                st.vbar.config(bg=bg, troughcolor=bg, activebackground=text_bg)

        # Re-render fields so per-label foreground colors (exported/normal) update
        sel = self.type_list.curselection()
        if sel:
            type_id, entry_idx = self._list_map[sel[0]]
            self._render_fields(type_id, entry_idx)

    def open_prefs_dialog(self):
        dlg = tk.Toplevel(self.root)
        dlg.title("Preferences")
        dlg.resizable(False, False)
        dlg.transient(self.root)
        dlg.grab_set()

        # Working copy so Cancel discards changes
        work = dict(self._prefs)

        pad = {"padx": 8, "pady": 4}

        # --- Fonts section ---
        font_frame = ttk.LabelFrame(dlg, text="Fonts", padding=8)
        font_frame.grid(row=0, column=0, columnspan=2, sticky="ew", **pad)

        ttk.Label(font_frame, text="UI font size:").grid(row=0, column=0, sticky="e", padx=(0,6), pady=3)
        ui_sz = tk.IntVar(value=work["ui_font_size"])
        ttk.Spinbox(font_frame, from_=7, to=24, textvariable=ui_sz, width=5).grid(row=0, column=1, sticky="w")

        ttk.Label(font_frame, text="Monospace font size:").grid(row=1, column=0, sticky="e", padx=(0,6), pady=3)
        mono_sz = tk.IntVar(value=work["mono_font_size"])
        ttk.Spinbox(font_frame, from_=7, to=24, textvariable=mono_sz, width=5).grid(row=1, column=1, sticky="w")

        # --- Colors section ---
        col_frame = ttk.LabelFrame(dlg, text="Colors", padding=8)
        col_frame.grid(row=1, column=0, columnspan=2, sticky="ew", **pad)

        color_keys = [
            ("exported_color",  "Exported field label:"),
            ("label_color",     "Normal field label:"),
            ("dim_color",       "Dim / secondary text:"),
            ("field_bg",        "Fields panel background:"),
            ("text_bg",         "Text area background:"),
            ("text_fg",         "Text area foreground:"),
        ]
        swatches = {}

        def make_color_row(r, key, lbl_text):
            ttk.Label(col_frame, text=lbl_text).grid(row=r, column=0, sticky="e", padx=(0,6), pady=3)
            swatch = tk.Label(col_frame, bg=work[key], width=4, relief="sunken", cursor="hand2")
            swatch.grid(row=r, column=1, sticky="w", padx=(0,4))
            swatches[key] = swatch

            def pick(k=key, sw=swatch):
                result = colorchooser.askcolor(color=work[k], parent=dlg, title=f"Choose color: {k}")
                if result and result[1]:
                    work[k] = result[1]
                    sw.config(bg=result[1])

            ttk.Button(col_frame, text="Pick…", command=pick, width=6).grid(row=r, column=2, padx=2)

        for i, (k, lbl) in enumerate(color_keys):
            make_color_row(i, k, lbl)

        # --- Theme presets ---
        preset_frame = ttk.LabelFrame(dlg, text="Quick Presets", padding=8)
        preset_frame.grid(row=2, column=0, columnspan=2, sticky="ew", **pad)

        def apply_preset(preset: dict):
            work.update(preset)
            ui_sz.set(work["ui_font_size"])
            mono_sz.set(work["mono_font_size"])
            for k, sw in swatches.items():
                sw.config(bg=work[k])

        ttk.Button(preset_frame, text="Light",
                   command=lambda: apply_preset({
                       "field_bg": "#f8f8f8", "text_bg": "#ffffff", "text_fg": "#000000",
                       "exported_color": "#1a6b1a", "label_color": "#333333", "dim_color": "#888888",
                   })).pack(side=tk.LEFT, padx=4)

        ttk.Button(preset_frame, text="Dark",
                   command=lambda: apply_preset({
                       "field_bg": "#1e1e1e", "text_bg": "#1e1e1e", "text_fg": "#d4d4d4",
                       "exported_color": "#4ec94e", "label_color": "#cccccc", "dim_color": "#777777",
                   })).pack(side=tk.LEFT, padx=4)

        ttk.Button(preset_frame, text="Solarized Dark",
                   command=lambda: apply_preset({
                       "field_bg": "#002b36", "text_bg": "#002b36", "text_fg": "#839496",
                       "exported_color": "#859900", "label_color": "#93a1a1", "dim_color": "#586e75",
                   })).pack(side=tk.LEFT, padx=4)

        ttk.Button(preset_frame, text="Reset Defaults",
                   command=lambda: apply_preset(dict(DEFAULT_PREFS))).pack(side=tk.RIGHT, padx=4)

        # --- Buttons ---
        btn_frame = ttk.Frame(dlg)
        btn_frame.grid(row=3, column=0, columnspan=2, pady=(4, 8))

        def on_apply():
            work["ui_font_size"]   = ui_sz.get()
            work["mono_font_size"] = mono_sz.get()
            self._prefs.update(work)
            self._apply_prefs()

        def on_ok():
            on_apply()
            self._save_prefs()
            dlg.destroy()

        def on_cancel():
            dlg.destroy()

        ttk.Button(btn_frame, text="Apply",  command=on_apply,  width=10).pack(side=tk.LEFT,  padx=4)
        ttk.Button(btn_frame, text="OK",     command=on_ok,     width=10).pack(side=tk.LEFT,  padx=4)
        ttk.Button(btn_frame, text="Cancel", command=on_cancel, width=10).pack(side=tk.LEFT,  padx=4)

    # ------------------------------------------------------------------
    # File ops
    # ------------------------------------------------------------------

    def load_file(self):
        path = filedialog.askopenfilename(
            title="Load dmidecode output or SMBIOS binary",
            filetypes=[
                ("All supported", "*.txt *.bin *.dmi"),
                ("Text (dmidecode)", "*.txt"),
                ("Binary SMBIOS",   "*.bin *.dmi"),
                ("All files",       "*.*"),
            ],
        )
        if not path:
            return
        if path.lower().endswith((".bin", ".dmi")):
            with open(path, "rb") as f:
                raw = f.read()
            self._load_bin(raw, os.path.basename(path))
        else:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                self.load_data(f.read())

    def load_bin_file(self):
        path = filedialog.askopenfilename(
            title="Load SMBIOS binary",
            filetypes=[
                ("SMBIOS binary", "*.bin *.dmi"),
                ("All files",     "*.*"),
            ],
        )
        if path:
            with open(path, "rb") as f:
                self._load_bin(f.read(), os.path.basename(path))

    def _load_bin(self, raw: bytes, filename: str = ""):
        """Parse and load raw SMBIOS binary data."""
        entries = parse_smbios_bin(raw)
        if not entries:
            messagebox.showerror("Error", "No SMBIOS structures found in binary file.\n"
                                 "Expected raw DMI table or dmidecode --dump-bin format.")
            return

        self.entries = entries
        self.entries_by_type = group_by_type(entries)
        self._init_field_vars()
        self._populate_list()

        # Show hex dump in raw tab
        hex_lines = [f"Binary SMBIOS: {filename}  ({len(raw)} bytes)\n"]
        for i in range(0, min(len(raw), 4096), 16):
            chunk = raw[i:i + 16]
            hex_part = " ".join(f"{b:02X}" for b in chunk).ljust(47)
            asc_part = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
            hex_lines.append(f"{i:08X}  {hex_part}  {asc_part}")
        if len(raw) > 4096:
            hex_lines.append(f"\n... ({len(raw) - 4096} more bytes truncated)")

        self.raw_text.config(state=tk.NORMAL)
        self.raw_text.delete("1.0", tk.END)
        self.raw_text.insert("1.0", "\n".join(hex_lines))
        self.raw_text.config(state=tk.DISABLED)

        self.status_var.set(
            f"Loaded binary: {filename} — "
            f"{len(entries)} entries across {len(self.entries_by_type)} DMI types."
        )
        if self.type_list.size():
            self.type_list.selection_set(0)
            self.type_list.event_generate("<<ListboxSelect>>")

    def run_dmidecode(self):
        try:
            r = subprocess.run(["sudo", "dmidecode"], capture_output=True,
                               text=True, timeout=15)
            if r.returncode != 0:
                messagebox.showerror("Error", f"dmidecode failed:\n{r.stderr}")
                return
            self.load_data(r.stdout)
        except FileNotFoundError:
            messagebox.showerror("Error", "dmidecode not found. Must be on Linux with dmidecode installed.")
        except subprocess.TimeoutExpired:
            messagebox.showerror("Error", "dmidecode timed out.")

    def paste_dialog(self):
        dlg = tk.Toplevel(self.root)
        dlg.title("Paste dmidecode output")
        dlg.geometry("750x520")
        dlg.transient(self.root)
        ttk.Label(dlg, text="Paste the full output of 'sudo dmidecode':").pack(pady=(8, 2))
        txt = scrolledtext.ScrolledText(dlg, font=("Courier", 9))
        txt.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)

        def ok():
            content = txt.get("1.0", tk.END).strip()
            dlg.destroy()
            if content:
                self.load_data(content)

        ttk.Button(dlg, text="Load", command=ok).pack(pady=6)
        dlg.grab_set()

    def save_profile(self):
        if not self.entries_by_type:
            messagebox.showwarning("Warning", "No data loaded.")
            return
        path = filedialog.asksaveasfilename(
            title="Save profile",
            defaultextension=".json",
            filetypes=[("JSON", "*.json"), ("All files", "*.*")],
        )
        if not path:
            return
        profile = {str(t): [e["data"] for e in entries]
                   for t, entries in self.entries_by_type.items()}
        with open(path, "w") as f:
            json.dump(profile, f, indent=2)
        self.status_var.set(f"Profile saved: {path}")

    def load_profile(self):
        if not self.entries_by_type:
            messagebox.showwarning("Warning", "Load dmidecode output first, then apply a profile.")
            return
        path = filedialog.askopenfilename(
            title="Load profile",
            filetypes=[("JSON", "*.json"), ("All files", "*.*")],
        )
        if not path:
            return
        with open(path, "r") as f:
            profile = json.load(f)

        for type_id_str, entries_data in profile.items():
            type_id = int(type_id_str)
            if type_id not in self.entries_by_type:
                continue
            for i, entry_data in enumerate(entries_data):
                if i >= len(self.entries_by_type[type_id]):
                    continue
                self.entries_by_type[type_id][i]["data"].update(entry_data)
                if type_id in self.field_vars and i < len(self.field_vars[type_id]):
                    for field, val in entry_data.items():
                        if field in self.field_vars[type_id][i]:
                            self.field_vars[type_id][i][field].set(
                                ", ".join(val) if isinstance(val, list) else str(val))

        # Refresh current view
        sel = self.type_list.curselection()
        if sel:
            self.on_type_select()
        self.status_var.set(f"Profile loaded: {path}")

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------

    def _current_entries(self) -> dict:
        """Return entries_by_type with current GUI values."""
        result = deepcopy(self.entries_by_type)
        for type_id, entries in result.items():
            fv = self.field_vars.get(type_id, [])
            for i, entry in enumerate(entries):
                if i < len(fv):
                    for field, var in fv[i].items():
                        entry["data"][field] = var.get()
        return result

    def _preview_libvirt(self):
        self.preview_text.delete("1.0", tk.END)
        self.preview_text.insert("1.0", generate_libvirt_xml(self._current_entries()))
        self.notebook.select(2)

    def _preview_qemu(self):
        self.preview_text.delete("1.0", tk.END)
        self.preview_text.insert("1.0", generate_qemu_args(self._current_entries()))
        self.notebook.select(2)

    def _copy_preview(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.preview_text.get("1.0", tk.END))
        self.status_var.set("Copied to clipboard.")

    def export_libvirt_file(self):
        xml = generate_libvirt_xml(self._current_entries())
        path = filedialog.asksaveasfilename(
            title="Export libvirt XML",
            defaultextension=".xml",
            filetypes=[("XML", "*.xml"), ("All files", "*.*")],
        )
        if path:
            with open(path, "w") as f:
                f.write(xml)
            self.status_var.set(f"Exported libvirt XML: {path}")

    def export_qemu_file(self):
        args = generate_qemu_args(self._current_entries())
        path = filedialog.asksaveasfilename(
            title="Export QEMU args",
            defaultextension=".txt",
            filetypes=[("Text", "*.txt"), ("All files", "*.*")],
        )
        if path:
            with open(path, "w") as f:
                f.write(args)
            self.status_var.set(f"Exported QEMU args: {path}")

    def apply_to_vm_xml(self):
        """Merge sysinfo block into a libvirt VM XML (virsh dumpxml output)."""
        src = filedialog.askopenfilename(
            title="Select VM XML (virsh dumpxml <vmname> > vm.xml)",
            filetypes=[("XML", "*.xml"), ("All files", "*.*")],
        )
        if not src:
            return

        with open(src, "r", encoding="utf-8") as f:
            content = f.read()

        sysinfo_block = generate_libvirt_xml(self._current_entries())
        # Strip the comments at the end (everything from empty line onwards)
        sysinfo_clean = sysinfo_block.split("\n\n")[0]

        if "<sysinfo" in content:
            content = re.sub(
                r"<sysinfo[^>]*>.*?</sysinfo>",
                sysinfo_clean,
                content,
                flags=re.DOTALL,
            )
        else:
            content = content.replace("<devices>", sysinfo_clean + "\n  <devices>", 1)

        if "<smbios" not in content:
            content = re.sub(
                r"(<os>)(.*?)(</os>)",
                r"\1\2  <smbios mode='sysinfo'/>\n  \3",
                content,
                flags=re.DOTALL,
            )

        dst = filedialog.asksaveasfilename(
            title="Save modified VM XML",
            defaultextension=".xml",
            initialfile=os.path.splitext(os.path.basename(src))[0] + "_smbios.xml",
            filetypes=[("XML", "*.xml"), ("All files", "*.*")],
        )
        if dst:
            with open(dst, "w", encoding="utf-8") as f:
                f.write(content)
            self.status_var.set(f"VM XML saved: {dst}")
            messagebox.showinfo(
                "Done",
                f"Modified VM XML saved to:\n{dst}\n\n"
                "Apply with:\n  virsh define \"{dst}\"\n"
                "Then restart the VM.",
            )

    # ------------------------------------------------------------------
    # Tools
    # ------------------------------------------------------------------

    def _set_field(self, type_id: int, field: str, value: str, entry_idx: int = 0):
        if type_id not in self.entries_by_type:
            messagebox.showwarning("Warning", f"Type {type_id} not found in loaded data.")
            return
        self.entries_by_type[type_id][entry_idx]["data"][field] = value
        fv = self.field_vars.get(type_id, [])
        if entry_idx < len(fv) and field in fv[entry_idx]:
            fv[entry_idx][field].set(value)
        # Refresh if currently shown
        sel = self.type_list.curselection()
        if sel:
            t, i = self._list_map[sel[0]]
            if t == type_id and i == entry_idx:
                self._render_fields(type_id, entry_idx)

    def randomize_uuid(self):
        if not self.entries_by_type:
            messagebox.showwarning("Warning", "No data loaded.")
            return
        new_uuid = str(uuid.uuid4()).upper()
        self._set_field(1, "UUID", new_uuid)
        self.status_var.set(f"UUID randomized: {new_uuid}")

    def randomize_serial(self):
        if not self.entries_by_type:
            messagebox.showwarning("Warning", "No data loaded.")
            return
        import random, string
        new_serial = "".join(random.choices(string.ascii_uppercase + string.digits, k=12))
        self._set_field(1, "Serial Number", new_serial)
        self.status_var.set(f"System serial randomized: {new_serial}")

    def randomize_all_serials(self):
        if not self.entries_by_type:
            messagebox.showwarning("Warning", "No data loaded.")
            return
        import random, string

        def rand_serial(n=12):
            return "".join(random.choices(string.ascii_uppercase + string.digits, k=n))

        count = 0
        for type_id in [1, 2, 3]:
            if type_id in self.entries_by_type:
                for idx in range(len(self.entries_by_type[type_id])):
                    self._set_field(type_id, "Serial Number", rand_serial(), entry_idx=idx)
                    count += 1
        self.status_var.set(f"Randomized {count} serial number(s).")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    root = tk.Tk()
    app = App(root)

    # Load file from CLI arg if given
    if len(sys.argv) > 1 and os.path.isfile(sys.argv[1]):
        path = sys.argv[1]
        try:
            if path.lower().endswith((".bin", ".dmi")):
                with open(path, "rb") as f:
                    app._load_bin(f.read(), os.path.basename(path))
            else:
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    app.load_data(f.read())
        except Exception as e:
            messagebox.showerror("Error", f"Failed to load {path}:\n{e}")

    root.mainloop()


if __name__ == "__main__":
    main()
