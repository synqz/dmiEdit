# dmiEdit

A single-file desktop GUI for reading, editing, and exporting **SMBIOS / DMI data** for **KVM/QEMU virtual machines**.

`dmiEdit` takes DMI data from a real machine (or a saved dump), lets you edit any field in a simple form, and exports the result as **libvirt `<sysinfo>` XML** or **QEMU `-smbios` arguments** — so a virtual machine can present the SMBIOS values you choose (vendor, product name, serials, UUID, asset tags, etc.).

> **Note:** `dmidecode` is read-only — it reads firmware tables, it doesn't write them. `dmiEdit` does **not** modify your host's physical firmware. It reads DMI data as a *source*, and produces SMBIOS configuration for VMs you run with libvirt/QEMU.

---

## Contents

The repository is intentionally minimal:

| File | Description |
|------|-------------|
| `dmi_gui.py` | The entire application — a self-contained Python/Tkinter GUI (~1,460 lines). |
| `README.md` | This file. |

There are no external dependencies beyond the Python standard library.

---

## Purpose

When you run a VM under KVM/QEMU, the guest sees SMBIOS/DMI tables that describe its "hardware." Both libvirt and QEMU let you override these tables, but doing so by hand means hunting through `dmidecode` output and hand-writing XML or long `-smbios` strings.

`dmiEdit` streamlines that workflow:

1. **Capture** DMI data from a physical machine (or load a saved dump).
2. **Edit** the fields you care about in a form-based UI.
3. **Export** ready-to-use libvirt XML or QEMU command-line arguments.

Typical uses include building consistent SMBIOS profiles for VMs, testing software that reads DMI/SMBIOS fields, and reproducing a specific hardware profile inside a virtual machine.

---

## Features

- **Multiple input methods**
  - Run `dmidecode` directly (Linux; requires root).
  - Load a saved `dmidecode` text dump.
  - Paste `dmidecode` output into a dialog.
  - Load a raw binary SMBIOS table (`.bin`), e.g. `dmidecode --dump-bin` output or `/sys/firmware/dmi/tables/DMI`.
- **Built-in SMBIOS parsers** — both a text parser (for `dmidecode` output) and a binary decoder that understands `_SM_` / `_SM3_` entry points and decodes common structure types.
- **Form-based editing** of every parsed field, with a clear visual marker showing which fields are actually exported to libvirt/QEMU.
- **Two export targets**
  - **libvirt XML** — a `<sysinfo type='smbios'>` block ready to drop into a domain definition.
  - **QEMU args** — `-smbios type=…` strings for direct command-line use.
- **Export preview** tab to inspect output before saving, with copy-to-clipboard.
- **Apply to VM XML** — inject the generated `<sysinfo>` into an existing libvirt domain XML file.
- **Tools / randomisers** — generate a fresh Type 1 UUID, randomise the system serial, or randomise all serials at once.
- **Profiles** — save the current field set to JSON and reload it later.
- **Customisable UI** — adjustable fonts and colours, persisted to `~/.dmi_gui_prefs.json`.
- **Cross-platform** — runs on Linux (with live `dmidecode` support) and on Windows/macOS via the load-file / paste workflow.

---

## Supported SMBIOS types

The editor provides labelled, mapped fields for the most commonly customised structures:

| Type | Name | Exported to libvirt/QEMU |
|------|------|--------------------------|
| 0 | BIOS Information | ✅ |
| 1 | System Information | ✅ |
| 2 | Base Board Information | ✅ |
| 3 | Chassis Information | ✅ |
| 4 | Processor Information | — (editable / informational) |
| 17 | Memory Device | — (editable / informational) |

The binary decoder additionally recognises and names many other structure types (caches, slots, ports, TPM, etc.) for inspection.

---

## Requirements

- **Python 3.7+**
- **tkinter** (bundled with most Python installations; on some Linux distros install `python3-tk`)
- **`dmidecode`** — only needed for the live "Run dmidecode" feature on Linux. Reading live DMI requires root, so run with `sudo` for that path.

No third-party packages are required.

---

## Installation

```bash
git clone https://github.com/synqz/dmiEdit.git
cd dmiEdit
```

---

## Usage

Launch the GUI:

```bash
python dmi_gui.py
```

Optionally open a dump file on startup:

```bash
python dmi_gui.py /path/to/dmidecode_output.txt
```

To read live DMI on Linux, either use the **Run dmidecode** button while running as root, or capture a dump first and load it:

```bash
sudo dmidecode > dmi.txt
python dmi_gui.py dmi.txt
```

Then:

1. Select an SMBIOS type from the list on the left.
2. Edit fields in the **Fields** tab. Fields marked with a dot are the ones included in libvirt/QEMU export.
3. Open the **Export Preview** tab to review the generated **libvirt XML** or **QEMU args**.
4. Export to a file, copy to clipboard, or use **Apply to VM XML** to insert the `<sysinfo>` block into an existing domain definition.

To use the libvirt output, add the generated `<sysinfo>` block to your domain and reference it inside `<os>`:

```xml
<smbios mode='sysinfo'/>
```

---

## How it works

- `parse_dmidecode()` turns `dmidecode` text output into structured entries grouped by DMI type.
- `parse_smbios_bin()` / `_parse_smbios_table()` decode raw SMBIOS binary tables, handling the `_SM_` and `_SM3_` entry points and per-type field offsets.
- `generate_libvirt_xml()` and `generate_qemu_args()` map the edited fields back to libvirt section names and QEMU keys, skipping empty / "Not Specified" values and escaping output appropriately.
- The `App` class wires everything into a Tkinter interface with a type list, an editable field panel, a raw view, and an export-preview pane.

---

## License

No license file is currently included in the repository. Add one (for example `LICENSE`) to clarify how others may use, modify, and distribute the code.

---

## Disclaimer

This tool is intended for legitimate virtualization, development, and testing — building and customising SMBIOS profiles for VMs you own and operate. Make sure your use of any customised hardware identifiers complies with the terms of the software and services you run.
