import ctypes
from ctypes import wintypes
from hashlib import sha256


CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
ERROR_NOT_FOUND = 1168
MAX_CREDENTIAL_BYTES = 2560


class Credential(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(wintypes.BYTE)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


CredentialPointer = ctypes.POINTER(Credential)
wincred = ctypes.WinDLL("Advapi32.dll", use_last_error=True)
wincred.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(CredentialPointer)]
wincred.CredReadW.restype = wintypes.BOOL
wincred.CredWriteW.argtypes = [CredentialPointer, wintypes.DWORD]
wincred.CredWriteW.restype = wintypes.BOOL
wincred.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
wincred.CredDeleteW.restype = wintypes.BOOL
wincred.CredFree.argtypes = [ctypes.c_void_p]
wincred.CredFree.restype = None


def credential_target(role: str, provider: str, address: str) -> str:
    address_id = sha256(address.strip().rstrip("/").encode("utf-8")).hexdigest()
    return f"VR Live Subtitles/API/{role}/{provider}/{address_id}"


def read_key(target: str) -> str:
    record = CredentialPointer()
    if not wincred.CredReadW(target, CRED_TYPE_GENERIC, 0, ctypes.byref(record)):
        error = ctypes.get_last_error()
        if error == ERROR_NOT_FOUND:
            return ""
        raise ctypes.WinError(error)
    try:
        credential = record.contents
        return ctypes.string_at(credential.CredentialBlob, credential.CredentialBlobSize).decode("utf-8")
    finally:
        wincred.CredFree(record)


def store_key(target: str, key: str) -> None:
    if not key:
        if not wincred.CredDeleteW(target, CRED_TYPE_GENERIC, 0):
            error = ctypes.get_last_error()
            if error != ERROR_NOT_FOUND:
                raise ctypes.WinError(error)
        return

    secret = key.encode("utf-8")
    if len(secret) > MAX_CREDENTIAL_BYTES:
        raise ValueError("API 密钥太长，无法写入 Windows 凭据管理器。")
    blob = ctypes.create_string_buffer(secret, len(secret))
    credential = Credential()
    credential.Type = CRED_TYPE_GENERIC
    credential.TargetName = target
    credential.Comment = "VR Live Subtitles API key"
    credential.CredentialBlobSize = len(secret)
    credential.CredentialBlob = ctypes.cast(blob, ctypes.POINTER(wintypes.BYTE))
    credential.Persist = CRED_PERSIST_LOCAL_MACHINE
    try:
        if not wincred.CredWriteW(ctypes.byref(credential), 0):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        ctypes.memset(blob, 0, len(secret))
