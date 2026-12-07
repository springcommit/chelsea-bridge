import ctypes
import subprocess
import sys

from .core.constants import APPLICATION_ID

SERVICE = APPLICATION_ID

if sys.platform == 'linux':
    import gi

    gi.require_version('Secret', '1')
    from gi.repository import Secret

    SCHEMA = Secret.Schema.new(
        SERVICE,
        Secret.SchemaFlags.NONE,
        {
            'service': Secret.SchemaAttributeType.STRING,
            'account': Secret.SchemaAttributeType.STRING,
        },
    )

if sys.platform == 'win32':
    from ctypes import wintypes

    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_LOCAL_MACHINE = 2

    class Credential(ctypes.Structure):
        _fields_ = [
            ('Flags', wintypes.DWORD),
            ('Type', wintypes.DWORD),
            ('TargetName', wintypes.LPWSTR),
            ('Comment', wintypes.LPWSTR),
            ('LastWritten', wintypes.FILETIME),
            ('CredentialBlobSize', wintypes.DWORD),
            ('CredentialBlob', ctypes.POINTER(ctypes.c_char)),
            ('Persist', wintypes.DWORD),
            ('AttributeCount', wintypes.DWORD),
            ('Attributes', ctypes.c_void_p),
            ('TargetAlias', wintypes.LPWSTR),
            ('UserName', wintypes.LPWSTR),
        ]

    advapi32 = ctypes.WinDLL('advapi32', use_last_error=True)
    advapi32.CredWriteW.argtypes = [ctypes.POINTER(Credential), wintypes.DWORD]
    advapi32.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                   ctypes.POINTER(ctypes.POINTER(Credential))]
    advapi32.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    advapi32.CredFree.argtypes = [ctypes.c_void_p]


def windows_save(target: str, account: str, secret: str) -> None:
    blob = secret.encode('utf-16-le')
    credential = Credential()
    credential.Type = CRED_TYPE_GENERIC
    credential.TargetName = target
    credential.UserName = account
    credential.CredentialBlobSize = len(blob)
    credential.CredentialBlob = ctypes.cast(ctypes.create_string_buffer(blob, len(blob)),
                                            ctypes.POINTER(ctypes.c_char))
    credential.Persist = CRED_PERSIST_LOCAL_MACHINE
    if not advapi32.CredWriteW(ctypes.byref(credential), 0):
        raise ctypes.WinError(ctypes.get_last_error())


def windows_load(target: str) -> str:
    found = ctypes.POINTER(Credential)()
    if not advapi32.CredReadW(target, CRED_TYPE_GENERIC, 0, ctypes.byref(found)):
        return ''
    try:
        size = found.contents.CredentialBlobSize
        return ctypes.string_at(found.contents.CredentialBlob, size).decode('utf-16-le')
    finally:
        advapi32.CredFree(found)


def windows_forget(target: str) -> None:
    advapi32.CredDeleteW(target, CRED_TYPE_GENERIC, 0)


class Secrets:

    def __init__(self, service: str):
        self.service = service

    def attributes(self, account: str) -> dict:
        return {'service': self.service, 'account': account}

    def target(self, account: str) -> str:
        return f'{SERVICE}/{self.service}/{account}'

    def save(self, account: str, secret: str) -> None:
        try:
            if sys.platform == 'linux':
                Secret.password_store_sync(
                    SCHEMA, self.attributes(account), Secret.COLLECTION_DEFAULT,
                    f'Chelsea {self.service} login for {account}', secret, None)
            elif sys.platform == 'darwin':
                subprocess.run(
                    ['security', 'add-generic-password', '-U', '-s', SERVICE,
                     '-a', self.target(account), '-w', secret],
                    check=True, capture_output=True)
            elif sys.platform == 'win32':
                windows_save(self.target(account), account, secret)
        except Exception as error:
            print(f'[chelsea] saving the login failed: {error}')

    async def load(self, account: str) -> str:
        try:
            if sys.platform == 'linux':
                return await Secret.password_lookup(SCHEMA, self.attributes(account), None) or ''
            if sys.platform == 'darwin':
                result = subprocess.run(
                    ['security', 'find-generic-password', '-s', SERVICE, '-a', self.target(account), '-w'],
                    capture_output=True, text=True)
                return result.stdout.strip() if result.returncode == 0 else ''
            if sys.platform == 'win32':
                return windows_load(self.target(account))
        except Exception as error:
            print(f'[chelsea] loading the login failed: {error}')
        return ''

    def forget(self, account: str) -> None:
        try:
            if sys.platform == 'linux':
                Secret.password_clear_sync(SCHEMA, self.attributes(account), None)
            elif sys.platform == 'darwin':
                subprocess.run(
                    ['security', 'delete-generic-password', '-s', SERVICE, '-a', self.target(account)],
                    capture_output=True)
            elif sys.platform == 'win32':
                windows_forget(self.target(account))
        except Exception as error:
            print(f'[chelsea] forgetting the login failed: {error}')
