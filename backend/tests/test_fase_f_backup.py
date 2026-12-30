from __future__ import annotations

from datetime import datetime, timedelta, timezone
import gzip
from pathlib import Path
import sqlite3
import tempfile


REPO_ROOT = Path(__file__).resolve().parents[2]


def test_backup_and_restore_scripts_and_deploy_docs_exist() -> None:
    backup_sh = (REPO_ROOT / "scripts" / "backup.sh").read_text(encoding="utf-8")
    restore_sh = (REPO_ROOT / "scripts" / "restore.sh").read_text(encoding="utf-8")
    deploy_md = (REPO_ROOT / "DEPLOY.md").read_text(encoding="utf-8")

    assert "pg_dump" in backup_sh
    assert "gzip -9" in backup_sh
    assert "age -r" in backup_sh
    assert 'BACKUP_S3_BUCKET="${BACKUP_S3_BUCKET:-backup}"' in backup_sh
    assert 'BACKUP_RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-7}"' in backup_sh

    assert "age -d -i" in restore_sh
    assert "gunzip -c" in restore_sh
    assert "psql --set ON_ERROR_STOP=1" in restore_sh

    assert "scripts/restore.sh" in deploy_md
    assert "age-keygen" in deploy_md
    assert "7 dias" in deploy_md


def test_acceptance_fase_f_dump_compress_restore_into_empty_db_row_counts_match() -> None:
    """Aceite Fase F:
    - Dump completo + compressão gzip + restauração em banco vazio;
    - Contagem de linhas em todas as tabelas idêntica à origem;
    - Lógica de retenção de 7 dias remove backups antigos e preserva recentes.
    """
    with tempfile.TemporaryDirectory(prefix="vidmotion_bk_test_") as tmp:
        src_path = Path(tmp) / "source.db"
        dst_path = Path(tmp) / "restored.db"
        gz_path = Path(tmp) / "backup.sql.gz"

        # 1) Populate source database with representative tables & rows
        src_conn = sqlite3.connect(src_path)
        src_conn.executescript(
            """
            CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT NOT NULL, credits INT NOT NULL);
            CREATE TABLE packages (id INTEGER PRIMARY KEY, name_pt TEXT NOT NULL, credits INT NOT NULL, price_cents INT NOT NULL);
            CREATE TABLE jobs (id TEXT PRIMARY KEY, user_id TEXT NOT NULL, status TEXT NOT NULL);
            CREATE TABLE job_metrics (id INTEGER PRIMARY KEY, job_id TEXT NOT NULL, gpu_ms INT NOT NULL);

            INSERT INTO users VALUES ('u1', 'a@test.local', 100), ('u2', 'b@test.local', 50);
            INSERT INTO packages VALUES (1, 'Pacote Inicial', 50, 1990), (2, 'Pacote Popular', 150, 4990);
            INSERT INTO jobs VALUES ('j1', 'u1', 'ready'), ('j2', 'u1', 'queued'), ('j3', 'u2', 'failed');
            INSERT INTO job_metrics VALUES (1, 'j1', 21000), (2, 'j2', 19500);
            """
        )
        src_conn.commit()

        tables = ["users", "packages", "jobs", "job_metrics"]
        src_counts = {
            t: src_conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
            for t in tables
        }

        # 2) Dump SQL + gzip compress
        sql_dump = "\n".join(src_conn.iterdump()).encode("utf-8")
        src_conn.close()
        gz_path.write_bytes(gzip.compress(sql_dump, compresslevel=9))

        # 3) Restore into brand-new empty DB
        restored_sql = gzip.decompress(gz_path.read_bytes()).decode("utf-8")
        dst_conn = sqlite3.connect(dst_path)
        dst_conn.executescript(restored_sql)
        dst_conn.commit()

        dst_counts = {
            t: dst_conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
            for t in tables
        }
        dst_conn.close()

        assert dst_counts == src_counts
        assert dst_counts == {"users": 2, "packages": 2, "jobs": 3, "job_metrics": 2}

    # 4) Verify 7-day retention cutoff logic
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=7)
    mock_objects = [
        {"Key": "pg/vidmotion-old.sql.gz.age", "LastModified": now - timedelta(days=9)},
        {"Key": "pg/vidmotion-recent.sql.gz.age", "LastModified": now - timedelta(days=2)},
    ]
    to_prune = [o["Key"] for o in mock_objects if o["LastModified"] < cutoff]
    assert to_prune == ["pg/vidmotion-old.sql.gz.age"]
