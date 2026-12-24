"""Backup criptografado do Pandora Astra (SQLite + storage) com restore.

Desenho (honesto sobre o que roda onde):

- Snapshot consistente do SQLite via API de backup do próprio sqlite3
  (``Connection.backup``): funciona com o app no ar em WAL, sem copiar o
  arquivo "no meio" de uma escrita. Depois: ``PRAGMA integrity_check`` e
  contagens por tabela gravadas no manifesto.
- Storage inteiro entra no mesmo arquivo (tar.gz), com caminho relativo,
  tamanho e SHA-256 de cada arquivo no manifesto. Symlinks são pulados e
  registrados (nunca segue link para fora do storage).
- Criptografia autenticada (AEAD), chave SOMENTE por variável de ambiente
  (``PANDORA_BACKUP_KEY``; gere com ``python -m app.services.backup keygen``
  e guarde fora da VM — sem a chave o backup não abre, por desenho):
    * se o pacote ``cryptography`` estiver instalado: AES-256-GCM em
      blocos de 1 MiB (nonce derivado por bloco, AAD = cabeçalho+índice+
      flag de último bloco; truncamento é detectado);
    * se não estiver (situação atual do requirements.txt): AEAD só com
      biblioteca padrão — fluxo HMAC-SHA256 em modo contador (HMAC como
      PRF) + encrypt-then-MAC com HMAC-SHA256, chaves derivadas por HKDF
      (RFC 5869). É construção padrão e auditável, mas NÃO é um algoritmo
      nomeado como AES-GCM; a recomendação de integração é adicionar
      ``cryptography`` ao requirements e instalar na VM — backups novos
      passam a sair em AES-256-GCM automaticamente e os antigos em
      formato stdlib continuam restauráveis (o algoritmo vai no cabeçalho).
  O mesmo envelope (``seal_bytes``/``unseal_bytes``) protege o segredo
  TOTP em repouso (app/services/mfa.py importa daqui).
- Destino fora da VM configurável por ambiente, sem gasto novo:
    * ``PANDORA_BACKUP_DIR``: pasta (ex.: pasta sincronizada OneDrive/
      Google Drive, compartilhamento de rede). É o caminho recomendado.
    * S3-compatível SOMENTE se as credenciais já existirem no ambiente
      (``PANDORA_BACKUP_S3_ENDPOINT/BUCKET/ACCESS_KEY/SECRET_KEY`` e
      opcional ``..._REGION``/``..._PREFIX``): PUT/GET/DELETE assinados
      SigV4 via httpx (já é dependência), sem SDK novo.
    * Sem nenhum dos dois: grava em ``<data_dir>/backups`` e o resultado
      diz ``offsite: False`` — nunca finge que saiu da VM.
- Retenção por quantidade (``PANDORA_BACKUP_RETENTION``, padrão 14) no
  destino em pasta e no S3 (apaga os mais antigos além do limite).
- Restore: verifica MAC/tag de tudo antes de extrair, rejeita membros
  com caminho absoluto ou ``..``, extrai para pasta destino, roda
  ``integrity_check`` no banco restaurado e confere contagens e hashes
  contra o manifesto. Restore testado = ``verify_backup`` +
  ``restore_backup`` em pasta temporária (ver testes e o .ps1).

CLI (usada pelo infrastructure/windows/Backup-Pandora.ps1):
    python -m app.services.backup keygen
    python -m app.services.backup create [--dest DIR] [--retention N]
    python -m app.services.backup verify <arquivo.enc>
    python -m app.services.backup restore <arquivo.enc> --to <pasta>
    python -m app.services.backup restore-test <arquivo.enc>
Nenhum segredo é impresso ou gravado em log/manifesto.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import io
import json
import os
import secrets
import sqlite3
import sys
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlparse

MAGIC = b"PASTRA01"
CHUNK_SIZE = 1024 * 1024
ALG_AES_GCM = "aes-256-gcm"
ALG_STDLIB = "hmac-sha256-ctr-etm"
BACKUP_PREFIX = "pandora-backup-"
COUNT_TABLES = ("users", "workspaces", "projects", "conversations",
                "messages", "usage_ledger", "subscriptions")


class BackupError(Exception):
    pass


class BackupNotConfigured(BackupError):
    pass


# --------------------------------------------------------------------------
# Chave e derivação
# --------------------------------------------------------------------------

def generate_key() -> str:
    """Nova chave base64 de 32 bytes para colocar no ambiente (fora do repo)."""
    return base64.b64encode(secrets.token_bytes(32)).decode()


def _load_key(env_name: str, fallback_env: str | None = None) -> bytes:
    raw = os.environ.get(env_name, "").strip()
    if not raw and fallback_env:
        raw = os.environ.get(fallback_env, "").strip()
    if not raw:
        raise BackupNotConfigured(
            f"{env_name} não configurada no ambiente; backup/MFA recusados "
            "(sem chave não há criptografia de verdade).")
    for decoder in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            decoded = decoder(raw + "=" * (-len(raw) % 4), validate=False)
        except Exception:  # noqa: BLE001 - tenta o próximo formato
            continue
        if len(decoded) >= 32:
            return hashlib.sha256(decoded).digest() if len(decoded) != 32 else decoded
    if len(raw) >= 32:  # passphrase longa: deriva, nunca usa crua
        return _hkdf(raw.encode(), salt=b"pandora-astra", info=b"master-key")
    raise BackupNotConfigured(
        f"{env_name} curta demais: use 32 bytes em base64 "
        "(python -m app.services.backup keygen).")


def backup_key() -> bytes:
    return _load_key("PANDORA_BACKUP_KEY")


def _hkdf(ikm: bytes, salt: bytes, info: bytes, length: int = 32) -> bytes:
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    out, block, counter = b"", b"", 1
    while len(out) < length:
        block = hmac.new(prk, block + info + bytes([counter]),
                         hashlib.sha256).digest()
        out += block
        counter += 1
    return out[:length]


def _aesgcm_available() -> bool:
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def default_alg() -> str:
    return ALG_AES_GCM if _aesgcm_available() else ALG_STDLIB


# --------------------------------------------------------------------------
# Envelope AEAD (bytes pequenos: segredo TOTP) e arquivo (streaming)
# --------------------------------------------------------------------------

def _xor_stream(data: bytes, enc_key: bytes, nonce: bytes,
                start_block: int = 0) -> bytes:
    """XOR com fluxo HMAC-SHA256(contador). XOR via int = velocidade de C."""
    if not data:
        return data
    keystream = bytearray()
    block = start_block
    while len(keystream) < len(data):
        keystream += hmac.new(enc_key, nonce + block.to_bytes(8, "big"),
                              hashlib.sha256).digest()
        block += 1
    return (int.from_bytes(data, "big")
            ^ int.from_bytes(bytes(keystream[:len(data)]), "big")
            ).to_bytes(len(data), "big")


def seal_bytes(plaintext: bytes, key: bytes, aad: bytes = b"",
               alg: str | None = None) -> str:
    """Cifra bytes pequenos; formato v1.<alg>.<nonce b64>.<ct+tag b64>."""
    alg = alg or default_alg()
    nonce = secrets.token_bytes(12 if alg == ALG_AES_GCM else 16)
    if alg == ALG_AES_GCM:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        ct = AESGCM(key).encrypt(nonce, plaintext, aad)
    elif alg == ALG_STDLIB:
        enc = _hkdf(key, nonce, b"seal-enc")
        mac_key = _hkdf(key, nonce, b"seal-mac")
        ct_body = _xor_stream(plaintext, enc, nonce)
        tag = hmac.new(mac_key, aad + nonce + ct_body, hashlib.sha256).digest()
        ct = ct_body + tag
    else:
        raise BackupError(f"algoritmo desconhecido: {alg}")
    b64 = lambda b: base64.urlsafe_b64encode(b).decode()  # noqa: E731
    return f"v1.{alg}.{b64(nonce)}.{b64(ct)}"


def unseal_bytes(sealed: str, key: bytes, aad: bytes = b"") -> bytes:
    try:
        version, alg, nonce_b64, ct_b64 = sealed.split(".", 3)
        if version != "v1":
            raise ValueError
        nonce = base64.urlsafe_b64decode(nonce_b64)
        ct = base64.urlsafe_b64decode(ct_b64)
    except Exception as exc:  # noqa: BLE001
        raise BackupError("valor cifrado em formato inválido") from exc
    if alg == ALG_AES_GCM:
        if not _aesgcm_available():
            raise BackupError("valor cifrado com AES-GCM mas o pacote "
                              "cryptography não está instalado")
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        try:
            return AESGCM(key).decrypt(nonce, ct, aad)
        except Exception as exc:  # noqa: BLE001
            raise BackupError("falha de autenticação ao decifrar") from exc
    if alg == ALG_STDLIB:
        if len(ct) < 32:
            raise BackupError("valor cifrado truncado")
        ct_body, tag = ct[:-32], ct[-32:]
        mac_key = _hkdf(key, nonce, b"seal-mac")
        expected = hmac.new(mac_key, aad + nonce + ct_body,
                            hashlib.sha256).digest()
        if not hmac.compare_digest(tag, expected):
            raise BackupError("falha de autenticação ao decifrar")
        enc = _hkdf(key, nonce, b"seal-enc")
        return _xor_stream(ct_body, enc, nonce)
    raise BackupError(f"algoritmo desconhecido: {alg}")


def _encrypt_file(src: Path, dst: Path, key: bytes, alg: str) -> None:
    nonce = secrets.token_bytes(12 if alg == ALG_AES_GCM else 16)
    header = json.dumps({
        "format": 1, "alg": alg,
        "nonce": base64.b64encode(nonce).decode(),
        "chunk_size": CHUNK_SIZE,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }, separators=(",", ":")).encode()
    prefix = MAGIC + len(header).to_bytes(4, "big") + header
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        fout.write(prefix)
        if alg == ALG_AES_GCM:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            cipher = AESGCM(key)
            index, chunk = 0, fin.read(CHUNK_SIZE)
            while True:
                nxt = fin.read(CHUNK_SIZE)
                final = not nxt
                nonce_i = (int.from_bytes(nonce, "big") ^ index).to_bytes(12, "big")
                aad = prefix + index.to_bytes(8, "big") + (b"\x01" if final else b"\x00")
                ct = cipher.encrypt(nonce_i, chunk, aad)
                fout.write(len(ct).to_bytes(4, "big") + ct)
                if final:
                    break
                index, chunk = index + 1, nxt
        elif alg == ALG_STDLIB:
            enc = _hkdf(key, nonce, b"backup-enc")
            mac_key = _hkdf(key, nonce, b"backup-mac")
            mac = hmac.new(mac_key, prefix, hashlib.sha256)
            block = 0
            while True:
                chunk = fin.read(CHUNK_SIZE)
                if not chunk:
                    break
                ct = _xor_stream(chunk, enc, nonce, start_block=block)
                block += (len(chunk) + 31) // 32
                frame = len(ct).to_bytes(4, "big") + ct
                mac.update(frame)
                fout.write(frame)
            fout.write(b"\x00\x00\x00\x00")  # frame final vazio
            mac.update(b"\x00\x00\x00\x00")
            fout.write(mac.digest())
        else:
            raise BackupError(f"algoritmo desconhecido: {alg}")


def _read_header(fin) -> tuple[bytes, dict]:
    magic = fin.read(8)
    if magic != MAGIC:
        raise BackupError("arquivo não é um backup Pandora Astra (magic)")
    raw_len = fin.read(4)
    if len(raw_len) != 4:
        raise BackupError("backup truncado no cabeçalho")
    header = fin.read(int.from_bytes(raw_len, "big"))
    try:
        meta = json.loads(header)
        meta["nonce_bytes"] = base64.b64decode(meta["nonce"])
    except Exception as exc:  # noqa: BLE001
        raise BackupError("cabeçalho de backup inválido") from exc
    return MAGIC + raw_len + header, meta


def _decrypt_file(src: Path, dst: Path, key: bytes) -> dict:
    with open(src, "rb") as fin:
        prefix, meta = _read_header(fin)
        alg, nonce = meta["alg"], meta["nonce_bytes"]
        if alg == ALG_STDLIB:
            # Passada 1: verifica o MAC de tudo ANTES de liberar plaintext.
            mac_key = _hkdf(key, nonce, b"backup-mac")
            mac = hmac.new(mac_key, prefix, hashlib.sha256)
            body_start = fin.tell()
            remaining = os.fstat(fin.fileno()).st_size - body_start
            if remaining < 36:
                raise BackupError("backup truncado")
            to_mac = remaining - 32
            while to_mac > 0:
                piece = fin.read(min(CHUNK_SIZE, to_mac))
                if not piece:
                    raise BackupError("backup truncado")
                mac.update(piece)
                to_mac -= len(piece)
            tag = fin.read(32)
            if not hmac.compare_digest(tag, mac.digest()):
                raise BackupError("MAC inválido: backup adulterado ou chave errada")
            # Passada 2: decifra.
            fin.seek(body_start)
            enc = _hkdf(key, nonce, b"backup-enc")
            block = 0
            with open(dst, "wb") as fout:
                while True:
                    raw_len = fin.read(4)
                    if len(raw_len) != 4:
                        raise BackupError("backup truncado nos frames")
                    size = int.from_bytes(raw_len, "big")
                    if size == 0:
                        break
                    ct = fin.read(size)
                    if len(ct) != size:
                        raise BackupError("backup truncado nos frames")
                    fout.write(_xor_stream(ct, enc, nonce, start_block=block))
                    block += (size + 31) // 32
        elif alg == ALG_AES_GCM:
            if not _aesgcm_available():
                raise BackupError("backup em AES-GCM mas o pacote "
                                  "cryptography não está instalado")
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            cipher = AESGCM(key)
            index, saw_final = 0, False
            with open(dst, "wb") as fout:
                while True:
                    raw_len = fin.read(4)
                    if len(raw_len) != 4:
                        raise BackupError("backup truncado (sem bloco final)")
                    size = int.from_bytes(raw_len, "big")
                    ct = fin.read(size)
                    if len(ct) != size:
                        raise BackupError("backup truncado nos frames")
                    # Último bloco é o que termina exatamente no EOF.
                    final = fin.peek(1) == b"" if hasattr(fin, "peek") else False
                    if not final:
                        pos = fin.tell()
                        final = fin.read(1) == b""
                        fin.seek(pos)
                    nonce_i = (int.from_bytes(nonce, "big") ^ index).to_bytes(12, "big")
                    aad = prefix + index.to_bytes(8, "big") + (b"\x01" if final else b"\x00")
                    try:
                        fout.write(cipher.decrypt(nonce_i, ct, aad))
                    except Exception as exc:  # noqa: BLE001
                        raise BackupError(
                            "falha de autenticação: backup adulterado ou "
                            "chave errada") from exc
                    index += 1
                    if final:
                        saw_final = True
                        break
            if not saw_final:
                raise BackupError("backup sem bloco final")
        else:
            raise BackupError(f"algoritmo desconhecido: {alg}")
    return meta


# --------------------------------------------------------------------------
# Snapshot + manifesto
# --------------------------------------------------------------------------

def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for piece in iter(lambda: fh.read(CHUNK_SIZE), b""):
            digest.update(piece)
    return digest.hexdigest()


def _db_counts_and_integrity(db_path: Path) -> tuple[dict, str]:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        counts = {}
        for table in COUNT_TABLES:
            if table in tables:
                counts[table] = conn.execute(
                    f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        counts["_tables"] = len(tables)
        return counts, integrity
    finally:
        conn.close()


def _snapshot_db(db_path: Path, snapshot_path: Path) -> None:
    if not db_path.is_file():
        raise BackupError(f"banco não encontrado: {db_path}")
    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(str(snapshot_path))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def create_backup(db_path: Path, storage_dir: Path, dest_dir: Path,
                  key: bytes | None = None, alg: str | None = None,
                  retention: int = 14, offsite: bool = True) -> dict:
    """Cria backup cifrado em dest_dir; devolve resumo (sem segredos)."""
    key = key or backup_key()
    alg = alg or default_alg()
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    name = f"{BACKUP_PREFIX}{stamp}.enc"
    final_path = dest_dir / name
    if final_path.exists():  # dois backups no mesmo segundo
        name = f"{BACKUP_PREFIX}{stamp}-{secrets.token_hex(3)}.enc"
        final_path = dest_dir / name

    with tempfile.TemporaryDirectory(prefix="pandora-backup-") as tmp:
        tmp_dir = Path(tmp)
        snapshot = tmp_dir / "pandora.db"
        _snapshot_db(Path(db_path), snapshot)
        counts, integrity = _db_counts_and_integrity(snapshot)
        if integrity != "ok":
            raise BackupError(f"integrity_check do snapshot: {integrity}")

        files, skipped = [], []
        storage_dir = Path(storage_dir)
        if storage_dir.is_dir():
            for path in sorted(storage_dir.rglob("*")):
                rel = path.relative_to(storage_dir).as_posix()
                if path.is_symlink():
                    skipped.append(rel)
                elif path.is_file():
                    files.append({"path": rel, "size": path.stat().st_size,
                                  "sha256": _sha256_file(path)})
        manifest = {
            "format": 1, "created_at": datetime.now(timezone.utc).isoformat(),
            "alg": alg,
            "db": {"file": "pandora.db", "size": snapshot.stat().st_size,
                   "sha256": _sha256_file(snapshot), "integrity": integrity,
                   "counts": counts},
            "storage_files": files, "skipped_symlinks": skipped,
            "storage_total_bytes": sum(f["size"] for f in files),
        }
        tar_path = tmp_dir / "backup.tar.gz"
        with tarfile.open(tar_path, "w:gz") as tar:
            manifest_bytes = json.dumps(manifest, indent=2).encode()
            info = tarfile.TarInfo("manifest.json")
            info.size = len(manifest_bytes)
            tar.addfile(info, io.BytesIO(manifest_bytes))
            tar.add(snapshot, arcname="pandora.db")
            for entry in files:
                tar.add(storage_dir / entry["path"],
                        arcname=f"storage/{entry['path']}")
        tmp_enc = dest_dir / (name + ".tmp")
        _encrypt_file(tar_path, tmp_enc, key, alg)
        os.replace(tmp_enc, final_path)

    sidecar = {**manifest, "backup_file": name,
               "ciphertext_sha256": _sha256_file(final_path),
               "ciphertext_size": final_path.stat().st_size,
               "offsite": offsite}
    (dest_dir / (name + ".manifest.json")).write_text(
        json.dumps(sidecar, indent=2), encoding="utf-8")
    removed = apply_retention(dest_dir, retention)
    return {"file": str(final_path), "name": name, "alg": alg,
            "offsite": offsite, "counts": counts,
            "storage_files": len(files),
            "storage_total_bytes": manifest["storage_total_bytes"],
            "ciphertext_size": sidecar["ciphertext_size"],
            "ciphertext_sha256": sidecar["ciphertext_sha256"],
            "retention_removed": removed}


def apply_retention(dest_dir: Path, retention: int) -> list[str]:
    if retention <= 0 or not dest_dir.is_dir():
        return []
    backups = sorted(dest_dir.glob(BACKUP_PREFIX + "*.enc"),
                     key=lambda p: p.name, reverse=True)
    removed = []
    for old in backups[retention:]:
        old.unlink(missing_ok=True)
        Path(str(old) + ".manifest.json").unlink(missing_ok=True)
        removed.append(old.name)
    return removed


def _extract_safely(tar_path: Path, dest: Path) -> dict:
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tar_path, "r:gz") as tar:
        members = tar.getmembers()
        for member in members:
            parts = Path(member.name).parts
            if (Path(member.name).is_absolute() or ".." in parts
                    or member.issym() or member.islnk()):
                raise BackupError(f"membro inseguro no backup: {member.name}")
        try:
            tar.extractall(dest, members=members, filter="data")
        except TypeError:  # Python antigo sem filter (validação acima vale)
            tar.extractall(dest, members=members)  # noqa: S202
    manifest_path = dest / "manifest.json"
    if not manifest_path.is_file():
        raise BackupError("backup sem manifesto interno")
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def _verify_extracted(dest: Path, manifest: dict) -> dict:
    db_path = dest / "pandora.db"
    if not db_path.is_file():
        raise BackupError("backup sem pandora.db")
    if _sha256_file(db_path) != manifest["db"]["sha256"]:
        raise BackupError("hash do banco restaurado não confere com o manifesto")
    counts, integrity = _db_counts_and_integrity(db_path)
    if integrity != "ok":
        raise BackupError(f"integrity_check do restore: {integrity}")
    if counts != manifest["db"]["counts"]:
        raise BackupError(f"contagens do restore {counts} != manifesto "
                          f"{manifest['db']['counts']}")
    for entry in manifest["storage_files"]:
        path = dest / "storage" / entry["path"]
        if not path.is_file() or _sha256_file(path) != entry["sha256"]:
            raise BackupError(f"arquivo de storage não confere: {entry['path']}")
    return {"integrity": integrity, "counts": counts,
            "storage_files": len(manifest["storage_files"])}


def restore_backup(backup_path: Path, dest_dir: Path,
                   key: bytes | None = None) -> dict:
    """Decifra (autenticando tudo), extrai e verifica integridade/contagens."""
    key = key or backup_key()
    dest_dir = Path(dest_dir)
    if dest_dir.exists() and any(dest_dir.iterdir()):
        raise BackupError(f"destino do restore não está vazio: {dest_dir}")
    with tempfile.TemporaryDirectory(prefix="pandora-restore-") as tmp:
        tar_path = Path(tmp) / "backup.tar.gz"
        meta = _decrypt_file(Path(backup_path), tar_path, key)
        manifest = _extract_safely(tar_path, dest_dir)
    result = _verify_extracted(dest_dir, manifest)
    return {"restored_to": str(dest_dir), "alg": meta["alg"],
            "created_at": manifest["created_at"], **result}


def verify_backup(backup_path: Path, key: bytes | None = None) -> dict:
    """Restore completo em pasta temporária + verificação; nada persiste."""
    with tempfile.TemporaryDirectory(prefix="pandora-verify-") as tmp:
        result = restore_backup(backup_path, Path(tmp) / "restore", key=key)
    result["verified"] = True
    return result


# --------------------------------------------------------------------------
# S3-compatível opcional (só se credencial já existir no ambiente)
# --------------------------------------------------------------------------

def _sigv4_headers(method: str, url: str, payload_hash: str,
                   access_key: str, secret_key: str, region: str,
                   service: str = "s3", now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    parsed = urlparse(url)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    canonical_uri = quote(parsed.path or "/", safe="/~")
    canonical_query = "&".join(sorted(parsed.query.split("&"))) if parsed.query else ""
    headers = {"host": parsed.netloc, "x-amz-content-sha256": payload_hash,
               "x-amz-date": amz_date}
    canonical_headers = "".join(f"{k}:{headers[k]}\n" for k in sorted(headers))
    signed_headers = ";".join(sorted(headers))
    canonical_request = "\n".join([method, canonical_uri, canonical_query,
                                   canonical_headers, signed_headers,
                                   payload_hash])
    scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join([
        "AWS4-HMAC-SHA256", amz_date, scope,
        hashlib.sha256(canonical_request.encode()).hexdigest()])
    k = hmac.new(("AWS4" + secret_key).encode(), date_stamp.encode(),
                 hashlib.sha256).digest()
    for part in (region, service, "aws4_request"):
        k = hmac.new(k, part.encode(), hashlib.sha256).digest()
    signature = hmac.new(k, string_to_sign.encode(), hashlib.sha256).hexdigest()
    return {**headers, "Authorization": (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}")}


class S3Destination:
    """Upload/listagem/retenção S3-compatível sem SDK (SigV4 + httpx)."""

    def __init__(self, endpoint: str, bucket: str, access_key: str,
                 secret_key: str, region: str = "us-east-1",
                 prefix: str = "pandora-astra/", client=None):
        self.base = f"{endpoint.rstrip('/')}/{bucket}"
        self.access_key, self.secret_key = access_key, secret_key
        self.region, self.prefix = region, prefix
        self._client = client

    @classmethod
    def from_env(cls) -> "S3Destination | None":
        endpoint = os.environ.get("PANDORA_BACKUP_S3_ENDPOINT", "").strip()
        bucket = os.environ.get("PANDORA_BACKUP_S3_BUCKET", "").strip()
        access = os.environ.get("PANDORA_BACKUP_S3_ACCESS_KEY", "").strip()
        secret = os.environ.get("PANDORA_BACKUP_S3_SECRET_KEY", "").strip()
        if not (endpoint and bucket and access and secret):
            return None
        return cls(endpoint, bucket, access, secret,
                   region=os.environ.get("PANDORA_BACKUP_S3_REGION",
                                         "us-east-1").strip() or "us-east-1",
                   prefix=os.environ.get("PANDORA_BACKUP_S3_PREFIX",
                                         "pandora-astra/"))

    def _request(self, method: str, key: str, body: bytes = b"",
                 query: str = ""):
        import httpx
        url = f"{self.base}/{quote(key, safe='/~')}"
        if query:
            url += "?" + query
        payload_hash = hashlib.sha256(body).hexdigest()
        headers = _sigv4_headers(method, url, payload_hash, self.access_key,
                                 self.secret_key, self.region)
        client = self._client or httpx.Client(timeout=120.0)
        try:
            resp = client.request(method, url, content=body, headers=headers)
        finally:
            if self._client is None:
                client.close()
        if resp.status_code >= 300:
            raise BackupError(f"S3 respondeu HTTP {resp.status_code} em {method}")
        return resp

    def upload(self, path: Path) -> str:
        key = self.prefix + path.name
        self._request("PUT", key, path.read_bytes())
        return key

    def list_backups(self) -> list[str]:
        query = "list-type=2&prefix=" + quote(self.prefix + BACKUP_PREFIX, safe="")
        resp = self._request("GET", "", query=query)
        import xml.etree.ElementTree as ET
        root = ET.fromstring(resp.content)
        keys = [el.text for el in root.iter()
                if el.tag.endswith("Key") and el.text
                and el.text.endswith(".enc")]
        return sorted(keys, reverse=True)

    def apply_retention(self, retention: int) -> list[str]:
        if retention <= 0:
            return []
        removed = []
        for key in self.list_backups()[retention:]:
            self._request("DELETE", key)
            self._request("DELETE", key + ".manifest.json")
            removed.append(key)
        return removed


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _settings_paths() -> tuple[Path, Path, Path]:
    from ..config import load_settings
    settings = load_settings()
    return settings.db_path, settings.storage_dir, settings.data_dir


def main(argv: list[str] | None = None) -> int:
    # Carrega .env (PANDORA_ENV_FILE) para verify/restore enxergarem a
    # chave igual ao create; sem imprimir segredo nenhum.
    try:
        from ..config import _load_dotenv
        _load_dotenv()
    except Exception:
        pass
    parser = argparse.ArgumentParser(prog="pandora-backup")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("keygen", help="imprime uma chave nova para o ambiente")
    create = sub.add_parser("create")
    create.add_argument("--dest", default=os.environ.get("PANDORA_BACKUP_DIR", ""))
    create.add_argument("--db", default="")
    create.add_argument("--storage", default="")
    create.add_argument("--retention", type=int,
                        default=int(os.environ.get("PANDORA_BACKUP_RETENTION", "14")))
    create.add_argument("--no-s3", action="store_true")
    verify = sub.add_parser("verify")
    verify.add_argument("file")
    restore = sub.add_parser("restore")
    restore.add_argument("file")
    restore.add_argument("--to", required=True)
    restore_test = sub.add_parser("restore-test")
    restore_test.add_argument("file")
    args = parser.parse_args(argv)

    try:
        if args.command == "keygen":
            print(generate_key())
            return 0
        if args.command == "create":
            db_path, storage_dir, data_dir = _settings_paths()
            if args.db:
                db_path = Path(args.db)
            if args.storage:
                storage_dir = Path(args.storage)
            offsite = bool(args.dest)
            dest = Path(args.dest) if args.dest else data_dir / "backups"
            result = create_backup(db_path, storage_dir, dest,
                                   retention=args.retention, offsite=offsite)
            s3 = None if args.no_s3 else S3Destination.from_env()
            if s3 is not None:
                result["s3_key"] = s3.upload(Path(result["file"]))
                sidecar = Path(result["file"] + ".manifest.json")
                s3.upload(sidecar)
                result["s3_retention_removed"] = s3.apply_retention(args.retention)
                result["offsite"] = True
            if not result["offsite"]:
                print("AVISO: PANDORA_BACKUP_DIR/S3 não configurados; backup "
                      "ficou DENTRO da VM (não é fora da VM).", file=sys.stderr)
            print(json.dumps(result, indent=2))
            return 0
        if args.command in ("verify", "restore-test"):
            print(json.dumps(verify_backup(Path(args.file)), indent=2))
            return 0
        if args.command == "restore":
            print(json.dumps(restore_backup(Path(args.file), Path(args.to)),
                             indent=2))
            return 0
    except BackupError as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
