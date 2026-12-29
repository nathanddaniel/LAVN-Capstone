"""Native Windows single-component opens for the local media service."""

from contextlib import contextmanager
import ctypes as ct
from ctypes import wintypes as w
import msvcrt
import os
import stat


_SHARE_READ = 1
_SHARE_WRITE = 2
_SHARE_DELETE = 4
_READ_ATTRIBUTES = 0x80
_READ_DATA_OR_LIST_DIRECTORY = 1
_WRITE_DATA = 2
_DELETE = 0x10000
_SYNCHRONIZE = 0x100000
_READ = _READ_ATTRIBUTES | _READ_DATA_OR_LIST_DIRECTORY | _SYNCHRONIZE
_OPEN_EXISTING = 3
_FILE_OPEN = 1
_FILE_CREATE = 2
_OPEN_REPARSE_POINT = 0x00200000
_BACKUP_SEMANTICS = 0x02000000
_SYNCHRONOUS_IO_NONALERT = 0x20
_CASE_INSENSITIVE = 0x40
_FILE_ATTRIBUTE_TAG_INFO = 9
_FILE_ID_BOTH_DIRECTORY_INFO = 10
_FILE_ID_BOTH_DIRECTORY_RESTART_INFO = 11
_FILE_ID_INFO = 18
_FILE_TYPE_DISK = 1
_INVALID_HANDLE = ct.c_void_p(-1).value
_NO_MORE_FILES = 18
_RENAME_INFORMATION = 10
_DISPOSITION_INFORMATION = 13
_WAIT_OBJECT_0 = 0
_WAIT_ABANDONED = 0x80
_WAIT_TIMEOUT = 0x102


class UnsafeWindowsPath(Exception):
    """The opened Windows object cannot safely be used as an archive component."""


class _UnicodeString(ct.Structure):
    _fields_ = [("length", w.USHORT), ("capacity", w.USHORT), ("buffer", w.LPWSTR)]


class _ObjectAttributes(ct.Structure):
    _fields_ = [("length", w.ULONG), ("root", w.HANDLE), ("name", ct.POINTER(_UnicodeString)),
                ("flags", w.ULONG), ("security", ct.c_void_p), ("qos", ct.c_void_p)]


class _IoStatus(ct.Structure):
    _fields_ = [("status_or_pointer", ct.c_void_p), ("information", ct.c_size_t)]


class _Attributes(ct.Structure):
    _fields_ = [("attributes", w.DWORD), ("tag", w.DWORD)]


class _FileId(ct.Structure):
    _fields_ = [("volume", ct.c_uint64), ("file_id", ct.c_ubyte * 16)]


class _DirectoryEntry(ct.Structure):
    _fields_ = [("next_offset", w.DWORD), ("file_index", w.DWORD),
                ("created", ct.c_int64), ("accessed", ct.c_int64), ("modified", ct.c_int64),
                ("changed", ct.c_int64), ("size", ct.c_int64), ("allocation", ct.c_int64),
                ("attributes", w.DWORD), ("name_length", w.DWORD), ("ea_size", w.DWORD),
                ("short_name_length", ct.c_char), ("short_name", w.WCHAR * 12),
                ("file_id", ct.c_int64), ("name", w.WCHAR)]


class _Rename(ct.Structure):
    _fields_ = [("replace", w.ULONG), ("directory", w.HANDLE),
                ("name_length", w.ULONG), ("name", w.WCHAR)]


_kernel = ct.WinDLL("kernel32", use_last_error=True)
_ntdll = ct.WinDLL("ntdll")
_kernel.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ct.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
_kernel.CreateFileW.restype = w.HANDLE
_kernel.GetDriveTypeW.argtypes = [w.LPCWSTR]
_kernel.GetDriveTypeW.restype = w.UINT
_kernel.GetFileType.argtypes = [w.HANDLE]
_kernel.GetFileType.restype = w.DWORD
_kernel.GetFileInformationByHandleEx.argtypes = [w.HANDLE, ct.c_int, ct.c_void_p, w.DWORD]
_kernel.GetFileInformationByHandleEx.restype = w.BOOL
_kernel.CloseHandle.argtypes = [w.HANDLE]
_kernel.CloseHandle.restype = w.BOOL
_kernel.GetVolumeInformationByHandleW.argtypes = [
    w.HANDLE, w.LPWSTR, w.DWORD, ct.c_void_p, ct.c_void_p, ct.c_void_p, w.LPWSTR, w.DWORD,
]
_kernel.GetVolumeInformationByHandleW.restype = w.BOOL
_kernel.CreateMutexW.argtypes = [ct.c_void_p, w.BOOL, w.LPCWSTR]
_kernel.CreateMutexW.restype = w.HANDLE
_kernel.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
_kernel.WaitForSingleObject.restype = w.DWORD
_kernel.ReleaseMutex.argtypes = [w.HANDLE]
_kernel.ReleaseMutex.restype = w.BOOL
_ntdll.NtCreateFile.argtypes = [
    ct.POINTER(w.HANDLE), w.DWORD, ct.POINTER(_ObjectAttributes), ct.POINTER(_IoStatus),
    ct.c_void_p, w.ULONG, w.ULONG, w.ULONG, w.ULONG, ct.c_void_p, w.ULONG,
]
_ntdll.NtCreateFile.restype = w.LONG
_ntdll.NtSetInformationFile.argtypes = [
    w.HANDLE, ct.POINTER(_IoStatus), ct.c_void_p, w.ULONG, w.ULONG,
]
_ntdll.NtSetInformationFile.restype = w.LONG
_ntdll.RtlNtStatusToDosError.argtypes = [w.LONG]
_ntdll.RtlNtStatusToDosError.restype = w.ULONG


def close_handle(handle):
    _kernel.CloseHandle(handle)


@contextmanager
def maintenance_mutex(archive_identity):
    """Nonblocking archive lease across cooperating Windows processes."""
    volume, file_id = archive_identity
    name = f"Global\\LAVN-Retention-{volume:x}-{file_id:x}"
    handle = _kernel.CreateMutexW(None, False, name)
    if not handle:
        raise ct.WinError(ct.get_last_error())
    acquired = False
    try:
        result = _kernel.WaitForSingleObject(handle, 0)
        if result == _WAIT_TIMEOUT:
            yield False
            return
        if result not in (_WAIT_OBJECT_0, _WAIT_ABANDONED):
            raise ct.WinError(ct.get_last_error())
        acquired = True
        # Abandoned owners leave their durable intents for regular recovery.
        yield True
    finally:
        if acquired:
            _kernel.ReleaseMutex(handle)
        close_handle(handle)


def open_drive(anchor):
    # Fixed and removable local disks only.
    if _kernel.GetDriveTypeW(anchor) not in (2, 3):
        raise UnsafeWindowsPath
    handle = _kernel.CreateFileW(anchor, _READ, _SHARE_READ | _SHARE_WRITE, None, _OPEN_EXISTING,
                                 _OPEN_REPARSE_POINT | _BACKUP_SEMANTICS, None)
    if handle == _INVALID_HANDLE:
        raise ct.WinError(ct.get_last_error())
    return handle


def _check_name(name):
    if name in ("", ".", "..") or any(character in name for character in "\\/\0:"):
        raise UnsafeWindowsPath


def _open_relative(parent, name, access, share, disposition):
    _check_name(name)
    buffer = ct.create_unicode_buffer(name)
    size = len(name.encode("utf-16-le"))
    text = _UnicodeString(size, size + 2, ct.cast(buffer, w.LPWSTR))
    obj = _ObjectAttributes(ct.sizeof(_ObjectAttributes), parent, ct.pointer(text), _CASE_INSENSITIVE)
    ios = _IoStatus()
    handle = w.HANDLE()
    # One component relative to the held parent. Open reparse objects themselves
    # so the caller can reject their attributes on the actual returned handle.
    result = _ntdll.NtCreateFile(ct.byref(handle), access, ct.byref(obj), ct.byref(ios), None,
                                 0, share, disposition, _OPEN_REPARSE_POINT | _SYNCHRONOUS_IO_NONALERT,
                                 None, 0)
    if result < 0:
        raise ct.WinError(_ntdll.RtlNtStatusToDosError(result))
    return handle.value


def open_child(parent, name, *, directory, metadata_only=False, pin=False):
    share = _SHARE_READ | (_SHARE_WRITE if directory else 0)
    access = _READ
    if metadata_only:
        share = _SHARE_READ | _SHARE_WRITE | (0 if pin else _SHARE_DELETE)
        access = _READ_ATTRIBUTES | _SYNCHRONIZE
    return _open_relative(parent, name, access, share, _FILE_OPEN)


def open_maintenance_file(parent, name, *, journal=False, create=False):
    """Open the actual object without sharing write or delete access."""
    access = _READ | _DELETE | (_WRITE_DATA if journal else 0)
    return _open_relative(parent, name, access, _SHARE_READ, _FILE_CREATE if create else _FILE_OPEN)


def is_ntfs(handle):
    filesystem = ct.create_unicode_buffer(32)
    if not _kernel.GetVolumeInformationByHandleW(handle, None, 0, None, None, None, filesystem, len(filesystem)):
        raise ct.WinError(ct.get_last_error())
    return filesystem.value == "NTFS"


def _set_information(handle, information, size, kind):
    ios = _IoStatus()
    result = _ntdll.NtSetInformationFile(handle, ct.byref(ios), information, size, kind)
    if result < 0:
        raise ct.WinError(_ntdll.RtlNtStatusToDosError(result))


def rename_to_directory(handle, destination, name):
    _check_name(name)
    encoded = name.encode("utf-16-le")
    data = ct.create_string_buffer(ct.sizeof(_Rename) + len(encoded))
    info = _Rename.from_buffer(data)
    info.directory = destination
    info.name_length = len(encoded)
    ct.memmove(ct.addressof(data) + _Rename.name.offset, encoded, len(encoded))
    _set_information(handle, data, len(data), _RENAME_INFORMATION)


def remove_on_close(handle):
    disposition = ct.c_ubyte(1)
    _set_information(handle, ct.byref(disposition), ct.sizeof(disposition), _DISPOSITION_INFORMATION)


def checked_identity(handle, *, directory):
    attrs = _Attributes()
    if not _kernel.GetFileInformationByHandleEx(handle, _FILE_ATTRIBUTE_TAG_INFO, ct.byref(attrs), ct.sizeof(attrs)):
        raise ct.WinError(ct.get_last_error())
    if (attrs.attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or directory is not None and bool(attrs.attributes & stat.FILE_ATTRIBUTE_DIRECTORY) != directory
            or _kernel.GetFileType(handle) != _FILE_TYPE_DISK):
        raise UnsafeWindowsPath
    info = _FileId()
    if not _kernel.GetFileInformationByHandleEx(handle, _FILE_ID_INFO, ct.byref(info), ct.sizeof(info)):
        raise ct.WinError(ct.get_last_error())
    return info.volume, int.from_bytes(bytes(info.file_id), "little")


def directory_names(handle):
    """Enumerate names in bounded blocks from an already verified directory handle."""
    buffer = ct.create_string_buffer(64 * 1024)
    info_class = _FILE_ID_BOTH_DIRECTORY_RESTART_INFO
    name_offset = _DirectoryEntry.name.offset
    while _kernel.GetFileInformationByHandleEx(handle, info_class, buffer, len(buffer)):
        info_class = _FILE_ID_BOTH_DIRECTORY_INFO
        offset = 0
        while True:
            if offset + ct.sizeof(_DirectoryEntry) > len(buffer):
                raise UnsafeWindowsPath
            entry = _DirectoryEntry.from_buffer(buffer, offset)
            start = offset + name_offset
            end = start + entry.name_length
            if end > len(buffer) or not entry.name_length or entry.name_length % 2:
                raise UnsafeWindowsPath
            name = buffer[start:end].decode("utf-16-le", errors="surrogatepass")
            if name not in (".", ".."):
                yield name
            if not entry.next_offset:
                break
            if entry.next_offset < end - offset:
                raise UnsafeWindowsPath
            offset += entry.next_offset
    error = ct.get_last_error()
    if error != _NO_MORE_FILES:
        raise ct.WinError(error)


def to_read_fd(handle, *, writable=False):
    """Transfer ownership to a non-inheritable CRT descriptor."""
    access = os.O_RDWR if writable else os.O_RDONLY
    return msvcrt.open_osfhandle(handle, access | os.O_BINARY | os.O_NOINHERIT)
