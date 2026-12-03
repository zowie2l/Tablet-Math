"""Windows touch frame test: shows what the IR frame really sends.

Run:  python touch_test_win.py
Then put ONE finger on the frame, lift it, then put TWO fingers on and slide
them down. Press Ctrl+C to stop. Read (or screenshot) the lines it prints.
"""
import ctypes
import sys
import time
from ctypes import wintypes as W

if sys.platform != "win32":
    sys.exit("This test is for Windows only.")

user32 = ctypes.WinDLL("user32", use_last_error=True)
hid = ctypes.WinDLL("hid")
HIDP_OK = 0x00110000
WM_INPUT, RID_INPUT, RIM_TYPEHID = 0x00FF, 0x10000003, 2
RIDI_PREPARSEDDATA, RIDI_DEVICENAME, RIDEV_INPUTSINK = 0x20000005, 0x20000007, 0x100


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [("usUsagePage", W.USHORT), ("usUsage", W.USHORT),
                ("dwFlags", W.DWORD), ("hwndTarget", W.HWND)]


class RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [("dwType", W.DWORD), ("dwSize", W.DWORD),
                ("hDevice", W.HANDLE), ("wParam", W.WPARAM)]


class LINKNODE(ctypes.Structure):
    _fields_ = [("LinkUsage", W.USHORT), ("LinkUsagePage", W.USHORT),
                ("Parent", W.USHORT), ("NumberOfChildren", W.USHORT),
                ("NextSibling", W.USHORT), ("FirstChild", W.USHORT),
                ("Bits", W.ULONG), ("UserContext", ctypes.c_void_p)]


class HIDP_CAPS(ctypes.Structure):
    _fields_ = [("Usage", W.USHORT), ("UsagePage", W.USHORT),
                ("InputReportByteLength", W.USHORT),
                ("OutputReportByteLength", W.USHORT),
                ("FeatureReportByteLength", W.USHORT),
                ("Reserved", W.USHORT * 17),
                ("NumberLinkCollectionNodes", W.USHORT),
                ("NumberInputButtonCaps", W.USHORT),
                ("NumberInputValueCaps", W.USHORT),
                ("Others", W.USHORT * 7)]


user32.CreateWindowExW.argtypes = [W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, W.HWND,
                                   W.HMENU, W.HINSTANCE, W.LPVOID]
user32.CreateWindowExW.restype = W.HWND
user32.RegisterRawInputDevices.argtypes = [ctypes.POINTER(RAWINPUTDEVICE), W.UINT, W.UINT]
user32.GetRawInputData.argtypes = [W.HANDLE, W.UINT, W.LPVOID, ctypes.POINTER(W.UINT), W.UINT]
user32.GetRawInputData.restype = W.UINT
user32.GetRawInputDeviceInfoW.argtypes = [W.HANDLE, W.UINT, W.LPVOID, ctypes.POINTER(W.UINT)]
user32.GetRawInputDeviceInfoW.restype = W.UINT
user32.PeekMessageW.argtypes = [ctypes.POINTER(W.MSG), W.HWND, W.UINT, W.UINT, W.UINT]
user32.TranslateMessage.argtypes = [ctypes.POINTER(W.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(W.MSG)]
hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(HIDP_CAPS)]
hid.HidP_GetLinkCollectionNodes.argtypes = [ctypes.POINTER(LINKNODE),
                                            ctypes.POINTER(W.ULONG), ctypes.c_void_p]
hid.HidP_GetValueCaps.argtypes = [ctypes.c_int, ctypes.c_void_p,
                                  ctypes.POINTER(W.USHORT), ctypes.c_void_p]
hid.HidP_GetButtonCaps.argtypes = [ctypes.c_int, ctypes.c_void_p,
                                   ctypes.POINTER(W.USHORT), ctypes.c_void_p]
hid.HidP_GetUsageValue.argtypes = [ctypes.c_int, W.USHORT, W.USHORT, W.USHORT,
                                   ctypes.POINTER(W.ULONG), ctypes.c_void_p,
                                   ctypes.c_char_p, W.ULONG]
hid.HidP_GetUsages.argtypes = [ctypes.c_int, W.USHORT, W.USHORT, ctypes.POINTER(W.USHORT),
                               ctypes.POINTER(W.ULONG), ctypes.c_void_p,
                               ctypes.c_char_p, W.ULONG]
for f in (hid.HidP_GetCaps, hid.HidP_GetLinkCollectionNodes, hid.HidP_GetValueCaps,
          hid.HidP_GetButtonCaps, hid.HidP_GetUsageValue, hid.HidP_GetUsages):
    f.restype = ctypes.c_long

NAMES = {(0x0D, 0x22): "Finger", (0x0D, 0x42): "Tip", (0x0D, 0x51): "ContactID",
         (0x0D, 0x54): "ContactCount", (0x0D, 0x55): "ContactMax",
         (0x01, 0x30): "X", (0x01, 0x31): "Y", (0x0D, 0x04): "TouchScreen",
         (0x0D, 0x01): "Digitizer", (0x0D, 0x02): "Pen", (0x0D, 0x47): "Confidence",
         (0x0D, 0x48): "Width", (0x0D, 0x49): "Height", (0x0D, 0x32): "InRange",
         (0x01, 0x02): "Mouse", (0x0D, 0x56): "ScanTime"}


def name(page, usage):
    return NAMES.get((page, usage), f"page{page:#04x}/usage{usage:#04x}")


print("Windows says this PC supports", user32.GetSystemMetrics(95), "touch points at once")
print("Digitizer flags (SM_DIGITIZER):", hex(user32.GetSystemMetrics(94)))

hwnd = user32.CreateWindowExW(0, "STATIC", "touch-test", 0, 0, 0, 0, 0, W.HWND(-3),
                              None, None, None)
wanted = (RAWINPUTDEVICE * 2)(RAWINPUTDEVICE(0x0D, 0x04, RIDEV_INPUTSINK, hwnd),
                              RAWINPUTDEVICE(0x0D, 0x01, RIDEV_INPUTSINK, hwnd))
if not user32.RegisterRawInputDevices(wanted, 2, ctypes.sizeof(RAWINPUTDEVICE)):
    sys.exit(f"RegisterRawInputDevices failed: {ctypes.get_last_error()}")
print("Listening. Touch the frame with 1 finger, then 2 fingers and slide down. Ctrl+C to stop.\n")

devices = {}
header_size = ctypes.sizeof(RAWINPUTHEADER)


def describe(handle):
    size = W.UINT(0)
    user32.GetRawInputDeviceInfoW(handle, RIDI_DEVICENAME, None, ctypes.byref(size))
    dev_name = ctypes.create_unicode_buffer(size.value + 1)
    user32.GetRawInputDeviceInfoW(handle, RIDI_DEVICENAME, dev_name, ctypes.byref(size))
    size = W.UINT(0)
    user32.GetRawInputDeviceInfoW(handle, RIDI_PREPARSEDDATA, None, ctypes.byref(size))
    data = ctypes.create_string_buffer(max(1, size.value))
    user32.GetRawInputDeviceInfoW(handle, RIDI_PREPARSEDDATA, data, ctypes.byref(size))
    caps = HIDP_CAPS()
    hid.HidP_GetCaps(data, ctypes.byref(caps))
    print("=" * 70)
    print("DEVICE:", dev_name.value)
    print(f"  top collection: {name(caps.UsagePage, caps.Usage)}, "
          f"input report {caps.InputReportByteLength} bytes")
    count = W.ULONG(caps.NumberLinkCollectionNodes)
    nodes = (LINKNODE * max(1, count.value))()
    hid.HidP_GetLinkCollectionNodes(nodes, ctypes.byref(count), data)
    print("  collections:", ", ".join(f"[{i}] {name(n.LinkUsagePage, n.LinkUsage)}"
                                      for i, n in enumerate(nodes[:count.value])))
    n = W.USHORT(caps.NumberInputValueCaps)
    vcaps = ctypes.create_string_buffer(72 * max(1, n.value))
    hid.HidP_GetValueCaps(0, vcaps, ctypes.byref(n), data)
    for i in range(n.value):
        c = vcaps.raw[i * 72:(i + 1) * 72]
        page = int.from_bytes(c[0:2], "little")
        rid = c[2]
        link = int.from_bytes(c[6:8], "little")
        lo = int.from_bytes(c[40:44], "little", signed=True)
        hi = int.from_bytes(c[44:48], "little", signed=True)
        usage = int.from_bytes(c[56:58], "little")
        print(f"  value: {name(page, usage):14s} collection {link:2d} report-id {rid} "
              f"range {lo}..{hi}")
    n = W.USHORT(caps.NumberInputButtonCaps)
    bcaps = ctypes.create_string_buffer(72 * max(1, n.value))
    hid.HidP_GetButtonCaps(0, bcaps, ctypes.byref(n), data)
    for i in range(n.value):
        c = bcaps.raw[i * 72:(i + 1) * 72]
        page = int.from_bytes(c[0:2], "little")
        link = int.from_bytes(c[6:8], "little")
        usage = int.from_bytes(c[56:58], "little")
        print(f"  button: {name(page, usage):14s} collection {link:2d}")
    print("=" * 70)
    fingers = [i for i in range(count.value)
               if nodes[i].LinkUsagePage == 0x0D and nodes[i].LinkUsage == 0x22]
    return {"data": data, "fingers": fingers, "shown": 0, "last": None}


def value(dev, page, link, usage, report):
    out = W.ULONG(0)
    ok = hid.HidP_GetUsageValue(0, page, link, usage, ctypes.byref(out), dev["data"],
                                report, len(report)) == HIDP_OK
    return out.value if ok else None


def tip(dev, link, report):
    usages = (W.USHORT * 16)()
    n = W.ULONG(16)
    if hid.HidP_GetUsages(0, 0x0D, link, usages, ctypes.byref(n), dev["data"],
                          report, len(report)) != HIDP_OK:
        return None
    return 0x42 in usages[:n.value]


def show(dev, report):
    parts = [f"report-id {report[0]}", f"count={value(dev, 0x0D, 0, 0x54, report)}"]
    for link in dev["fingers"] or [0]:
        parts.append(f"[id={value(dev, 0x0D, link, 0x51, report)} tip={tip(dev, link, report)} "
                     f"x={value(dev, 0x01, link, 0x30, report)} "
                     f"y={value(dev, 0x01, link, 0x31, report)}]")
    line = " ".join(parts)
    if dev["shown"] < 4:
        print("  raw:", report.hex(" "))
        dev["shown"] += 1
    if line != dev["last"]:
        print(time.strftime("%H:%M:%S"), line)
        dev["last"] = line


msg = W.MSG()
try:
    while True:
        while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            if msg.message == WM_INPUT:
                size = W.UINT(0)
                user32.GetRawInputData(msg.lParam, RID_INPUT, None, ctypes.byref(size),
                                       header_size)
                buf = ctypes.create_string_buffer(size.value)
                user32.GetRawInputData(msg.lParam, RID_INPUT, buf, ctypes.byref(size),
                                       header_size)
                header = RAWINPUTHEADER.from_buffer_copy(buf.raw[:header_size])
                if header.dwType == RIM_TYPEHID:
                    key = header.hDevice or 0
                    if key not in devices:
                        devices[key] = describe(header.hDevice)
                    raw = buf.raw
                    each = int.from_bytes(raw[header_size:header_size + 4], "little")
                    count = int.from_bytes(raw[header_size + 4:header_size + 8], "little")
                    for i in range(count):
                        start = header_size + 8 + i * each
                        show(devices[key], raw[start:start + each])
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        time.sleep(0.005)
except KeyboardInterrupt:
    print("Stopped.")
