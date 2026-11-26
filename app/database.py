"""Penyimpanan persisten data anomali SE2026 menggunakan NeonDB (PostgreSQL)."""
from contextlib import contextmanager
import os
from pathlib import Path

import pandas as pd
import psycopg
from psycopg.rows import dict_row

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


class DatabaseConfigError(RuntimeError):
    """Dilempar ketika DATABASE_URL (NeonDB) belum dikonfigurasi."""


def _read_dotenv() -> dict[str, str]:
    """Baca file .env sederhana jika ada di root project."""
    if not ENV_FILE.is_file():
        return {}
    hasil: dict[str, str] = {}
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        hasil[k.strip()] = v.strip().strip('"').strip("'")
    return hasil


def _get_database_url() -> str | None:
    """Ambil connection string NeonDB dari environment variable atau .env."""
    dotenv = _read_dotenv()
    for key in ("DATABASE_URL", "POSTGRES_URL", "NEON_DATABASE_URL"):
        val = os.environ.get(key) or dotenv.get(key)
        if val:
            if "sslmode=" not in val:
                sep = "&" if "?" in val else "?"
                val = f"{val}{sep}sslmode=require"
            return val
    return None


@contextmanager
def _connect():
    url = _get_database_url()
    if not url:
        raise DatabaseConfigError(
            "Variabel environment DATABASE_URL (NeonDB) belum diatur."
        )
    conn = psycopg.connect(url, row_factory=dict_row)
    try:
        with conn.transaction():
            yield conn
    finally:
        conn.close()


def init_db() -> bool:
    """Buat tabel PostgreSQL di NeonDB jika belum ada. Mengembalikan False jika belum dikonfigurasi."""
    if not _get_database_url():
        return False
    with _connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS datasets (
                id SERIAL PRIMARY KEY,
                filename TEXT NOT NULL,
                uploaded_at TEXT NOT NULL,
                n_anomali INTEGER NOT NULL,
                n_assignment INTEGER NOT NULL,
                is_active BOOLEAN NOT NULL DEFAULT TRUE
            );

            CREATE TABLE IF NOT EXISTS anomalies (
                id BIGSERIAL PRIMARY KEY,
                dataset_id INTEGER NOT NULL REFERENCES datasets(id) ON DELETE CASCADE,
                kode_kec TEXT NOT NULL,
                kecamatan TEXT NOT NULL,
                kode_desa TEXT NOT NULL,
                nama_desa TEXT NOT NULL,
                desa TEXT NOT NULL,
                assignment_id TEXT NOT NULL,
                jenis TEXT NOT NULL,
                nama_jenis TEXT NOT NULL,
                kelompok TEXT NOT NULL,
                status TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_anomalies_dataset ON anomalies(dataset_id);
            CREATE INDEX IF NOT EXISTS idx_anomalies_kec ON anomalies(dataset_id, kode_kec);
            """
        )
    return True


def get_db_info() -> dict:
    """Informasi status koneksi NeonDB."""
    configured = _get_database_url() is not None
    return {
        "engine": "NeonDB (PostgreSQL)",
        "configured": configured,
        "ephemeral": False,
    }


def save_dataset(df: pd.DataFrame, filename: str, uploaded_at: str) -> int | None:
    """Simpan dataset baru ke NeonDB dan jadikan sebagai dataset aktif."""
    if not init_db():
        return None

    n_anomali = len(df)
    n_assignment = int(df["Assignment ID"].nunique())

    rows = zip(
        df["Kode Kec"].fillna("").astype(str),
        df["kecamatan"].fillna("").astype(str),
        df["Kode Desa"].fillna("").astype(str),
        df["nama_desa"].fillna("").astype(str),
        df["desa"].fillna("").astype(str),
        df["Assignment ID"].fillna("").astype(str),
        df["jenis"].fillna("").astype(str),
        df["nama_jenis"].fillna("").astype(str),
        df["kelompok"].fillna("").astype(str),
        df["status"].fillna("Belum").astype(str),
    )

    with _connect() as conn:
        conn.execute("UPDATE datasets SET is_active = FALSE WHERE is_active = TRUE")
        row = conn.execute(
            """
            INSERT INTO datasets (filename, uploaded_at, n_anomali, n_assignment, is_active)
            VALUES (%s, %s, %s, %s, TRUE)
            RETURNING id
            """,
            (filename, uploaded_at, n_anomali, n_assignment),
        ).fetchone()
        dataset_id = int(row["id"])

        with conn.cursor().copy(
            """
            COPY anomalies (
                dataset_id, kode_kec, kecamatan, kode_desa, nama_desa,
                desa, assignment_id, jenis, nama_jenis, kelompok, status
            ) FROM STDIN
            """
        ) as copy:
            for r in rows:
                copy.write_row((dataset_id, *r))

    return dataset_id


def load_active_dataset() -> tuple[pd.DataFrame, dict] | None:
    """Muat dataset aktif dari NeonDB ke DataFrame."""
    if not init_db():
        return None
    with _connect() as conn:
        meta = conn.execute(
            """
            SELECT id, filename, uploaded_at, n_anomali, n_assignment
            FROM datasets
            WHERE is_active = TRUE
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()
        if not meta:
            return None
        rows = conn.execute(
            """
            SELECT kode_kec, kecamatan, kode_desa, nama_desa, desa,
                   assignment_id, jenis, nama_jenis, kelompok, status
            FROM anomalies
            WHERE dataset_id = %s
            """,
            (meta["id"],),
        ).fetchall()

    columns = [
        "Kode Kec", "kecamatan", "Kode Desa", "nama_desa", "desa",
        "Assignment ID", "jenis", "nama_jenis", "kelompok", "status",
    ]
    df = pd.DataFrame(
        [
            (
                r["kode_kec"], r["kecamatan"], r["kode_desa"], r["nama_desa"], r["desa"],
                r["assignment_id"], r["jenis"], r["nama_jenis"], r["kelompok"], r["status"],
            )
            for r in rows
        ],
        columns=columns,
    )
    return df, {
        "id": meta["id"],
        "file": meta["filename"],
        "waktu": meta["uploaded_at"],
    }


def list_datasets() -> list[dict]:
    """Daftar riwayat dataset yang tersimpan di NeonDB."""
    if not init_db():
        return []
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT id, filename, uploaded_at, n_anomali, n_assignment, is_active
            FROM datasets
            ORDER BY id DESC
            """
        ).fetchall()
    return [
        {
            "id": r["id"],
            "file": r["filename"],
            "waktu": r["uploaded_at"],
            "n_anomali": r["n_anomali"],
            "n_assignment": r["n_assignment"],
            "aktif": bool(r["is_active"]),
        }
        for r in rows
    ]


def activate_dataset(dataset_id: int) -> bool:
    """Aktifkan dataset tertentu berdasarkan ID."""
    if not init_db():
        return False
    with _connect() as conn:
        exists = conn.execute("SELECT 1 FROM datasets WHERE id = %s", (dataset_id,)).fetchone()
        if not exists:
            return False
        conn.execute("UPDATE datasets SET is_active = FALSE WHERE is_active = TRUE")
        conn.execute("UPDATE datasets SET is_active = TRUE WHERE id = %s", (dataset_id,))
    return True


def delete_dataset(dataset_id: int) -> bool:
    """Hapus dataset berdasarkan ID; aktifkan dataset terbaru jika yang aktif dihapus."""
    if not init_db():
        return False
    with _connect() as conn:
        row = conn.execute("SELECT is_active FROM datasets WHERE id = %s", (dataset_id,)).fetchone()
        if not row:
            return False
        was_active = bool(row["is_active"])
        conn.execute("DELETE FROM datasets WHERE id = %s", (dataset_id,))
        if was_active:
            latest = conn.execute("SELECT id FROM datasets ORDER BY id DESC LIMIT 1").fetchone()
            if latest:
                conn.execute("UPDATE datasets SET is_active = TRUE WHERE id = %s", (latest["id"],))
    return True
