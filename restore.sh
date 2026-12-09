#!/usr/bin/env bash
# Restore MallReceipts from a backup file into a clean Docker volume (Practical Work 8).
#   bash restore.sh backups/mallreceipts-<time>.sqlite [volume]
# The old container is removed, the backup is copied into the (new) volume and
# the app is started on it again.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

backup=${1:?Usage: bash restore.sh backups/FILE.sqlite [volume]}
volume=${2:-mallreceipts-data-new}
image=mallreceipts:1
container=${MALL_CONTAINER:-mallreceipts}

[ -f "$backup" ] || { echo "Backup file not found: $backup" >&2; exit 1; }
check=$(python3 -c "
import sqlite3, sys
db = sqlite3.connect(sys.argv[1])
print(db.execute('PRAGMA integrity_check').fetchone()[0])
" "$backup")
[ "$check" = "ok" ] || { echo "Backup failed the integrity check: $check" >&2; exit 1; }

docker rm -f "$container" >/dev/null 2>&1 || true
docker volume create "$volume" >/dev/null

dir=$(cd "$(dirname "$backup")" && pwd)
name=$(basename "$backup")
# a short helper container (as root) copies the backup into the volume
docker run --rm --user 0 \
    --mount "type=volume,src=$volume,dst=/data" \
    --mount "type=bind,src=$dir,dst=/backup,readonly" \
    "$image" sh -c "cp /backup/$name /data/mall.sqlite && rm -f /data/mall.sqlite-wal /data/mall.sqlite-shm && chown 10001:10001 /data/mall.sqlite"

docker run -d --name "$container" -p 127.0.0.1:8080:8080 \
    --mount "type=volume,src=$volume,dst=/data" "$image" >/dev/null
for _ in $(seq 1 50); do
    if curl --noproxy '*' -fsS --max-time 1 http://127.0.0.1:8080/health >/dev/null 2>&1; then
        echo "Restored from $backup into volume $volume. MallReceipts is up on http://127.0.0.1:8080"
        exit 0
    fi
    sleep 0.3
done
docker logs "$container" >&2
echo "Service did not become ready" >&2
exit 1
