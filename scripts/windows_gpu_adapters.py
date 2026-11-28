"""Read-only DXGI adapter enumeration for reproducible DirectML device selection."""

import ctypes as ct
import uuid
from ctypes import wintypes as wt


class AdapterDesc(ct.Structure):
    _fields_ = [
        ("description", wt.WCHAR * 128),
        ("vendor", wt.UINT),
        ("device", wt.UINT),
        ("subsystem", wt.UINT),
        ("revision", wt.UINT),
        ("video_memory", ct.c_size_t),
        ("system_memory", ct.c_size_t),
        ("shared_memory", ct.c_size_t),
        ("luid_low", wt.DWORD),
        ("luid_high", wt.LONG),
        ("flags", wt.UINT),
    ]


def method(pointer, index, restype, *args):
    table = ct.cast(pointer, ct.POINTER(ct.POINTER(ct.c_void_p))).contents
    return ct.WINFUNCTYPE(restype, ct.c_void_p, *args)(table[index])


def adapters():
    dxgi = ct.WinDLL("dxgi")
    factory = ct.c_void_p()
    guid = (ct.c_ubyte * 16).from_buffer_copy(uuid.UUID("770aae78-f26f-4dba-a829-253c83d1b387").bytes_le)
    dxgi.CreateDXGIFactory1.argtypes = [ct.c_void_p, ct.POINTER(ct.c_void_p)]
    dxgi.CreateDXGIFactory1.restype = ct.c_long
    if dxgi.CreateDXGIFactory1(ct.byref(guid), ct.byref(factory)) < 0:
        raise RuntimeError("DXGI factory unavailable")
    result = []
    try:
        for index in range(16):
            adapter = ct.c_void_p()
            hr = method(factory, 12, ct.c_long, wt.UINT, ct.POINTER(ct.c_void_p))(
                factory, index, ct.byref(adapter)
            )
            if hr < 0:
                break
            try:
                desc = AdapterDesc()
                if method(adapter, 10, ct.c_long, ct.POINTER(AdapterDesc))(adapter, ct.byref(desc)) < 0:
                    raise RuntimeError("DXGI adapter description unavailable")
                result.append(
                    dict(
                        device_id=index,
                        name=desc.description,
                        vendor=hex(desc.vendor),
                        dedicated_mib=desc.video_memory // 1024**2,
                        flags=desc.flags,
                    )
                )
            finally:
                method(adapter, 2, wt.ULONG)(adapter)
    finally:
        method(factory, 2, wt.ULONG)(factory)
    return result


if __name__ == "__main__":
    import json

    print(json.dumps(adapters(), ensure_ascii=False))
