#!/usr/bin/env bash
# Backup of the MallReceipts database (Practical Work 7).
# The copy is made with SQLite's backup API, so it is consistent even while the
# app is running. It is saved in ./backups on the host, outside the Docker volume.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

container=${MALL_CONTAINER:-mallreceipts}
mkdir -p backups
file="backups/mallreceipts-$(date -u +%Y%m%dT%H%M%SZ).sqlite"

# the python code runs inside the container and prints the time of the snapshot
snapshot=$(docker exec "$container" python -c "
import sqlite3
from datetime import datetime, timezone
src = sqlite3.connect('/data/mall.sqlite')
dst = sqlite3.connect('/tmp/snapshot.sqlite')
src.backup(dst)
dst.close()
src.close()
print(datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ'))
")
docker cp "$container:/tmp/snapshot.sqlite" "$file"
docker exec "$container" rm -f /tmp/snapshot.sqlite

# check the copy and write down the details next to it
check=$(python3 -c "
import sqlite3, sys
db = sqlite3.connect(sys.argv[1])
print(db.execute('PRAGMA integrity_check').fetchone()[0])
" "$file")
sum=$(sha256sum "$file" | cut -d' ' -f1)
printf 'snapshot_time=%s\nfile=%s\nsha256=%s\nintegrity=%s\n' "$snapshot" "$file" "$sum" "$check" > "$file.txt"

echo "BACKUP_FILE=$file"
echo "SNAPSHOT_TIME=$snapshot"
echo "SHA256=$sum"
echo "INTEGRITY_CHECK=$check"
echo "SIZE_BYTES=$(stat -c %s "$file")"
