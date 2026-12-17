"""Versioned SM4-CBC + HMAC-SHA256 encrypt-then-MAC, Base64 envelope."""
import base64
import hashlib
import hmac
import os

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt


class Vault:
    PREFIX = "sm4:v1:"

    def __init__(self, passphrase: str, salt: bytes):
        if len(passphrase) < 12:
            raise ValueError("主口令至少 12 个字符")
        material = Scrypt(salt=salt, length=48, n=2**15, r=8, p=1).derive(passphrase.encode("utf-8"))
        self.enc_key, self.mac_key = material[:16], material[16:]

    def encrypt(self, value: str, context: str) -> str:
        iv = os.urandom(16)
        padder = padding.PKCS7(128).padder()
        plain = padder.update(value.encode("utf-8")) + padder.finalize()
        enc = Cipher(algorithms.SM4(self.enc_key), modes.CBC(iv)).encryptor()
        payload = b"\x01" + iv + enc.update(plain) + enc.finalize()
        mac = hmac.new(self.mac_key, context.encode() + b"\0" + payload, hashlib.sha256).digest()
        return self.PREFIX + base64.b64encode(payload + mac).decode("ascii")

    def decrypt(self, value: str, context: str) -> str:
        try:
            if not value.startswith(self.PREFIX):
                raise ValueError()
            raw = base64.b64decode(value[len(self.PREFIX):], validate=True)
            payload, tag = raw[:-32], raw[-32:]
            expected = hmac.new(self.mac_key, context.encode() + b"\0" + payload, hashlib.sha256).digest()
            if len(payload) < 33 or payload[0] != 1 or not hmac.compare_digest(tag, expected):
                raise ValueError()
            dec = Cipher(algorithms.SM4(self.enc_key), modes.CBC(payload[1:17])).decryptor()
            padded = dec.update(payload[17:]) + dec.finalize()
            unpad = padding.PKCS7(128).unpadder()
            return (unpad.update(padded) + unpad.finalize()).decode("utf-8")
        except Exception as exc:
            raise ValueError("主口令错误或加密数据已损坏") from exc
