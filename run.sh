#!/usr/bin/env bash
# Helper commands for building and running MallReceipts in Docker.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

image=mallreceipts:1
container=mallreceipts
volume=mallreceipts-data

case "${1:-help}" in
    help|-h|--help)
        cat <<'TXT'
Usage: bash run.sh COMMAND
  build    Build the Docker image from the source in this folder
  up       Start the container (creates the data volume if needed)
  seed     Create the two test shops and their API tokens
  reset    Delete all products and receipts (fresh demo), keeps the test shops
  demo     Run the three acceptance checks and save the output in evidence/
  test     Run the automated unit tests in a throw-away container
  logs     Show the service log
  down     Stop and remove the container (the volume and its data stay)
TXT
        ;;
    build)
        docker build -t "$image" .
        docker image inspect "$image" --format '{{.Id}} {{.Architecture}}'
        ;;
    up)
        docker volume create "$volume" >/dev/null
        docker run -d --name "$container" -p 127.0.0.1:8080:8080 \
            --mount "type=volume,src=$volume,dst=/data" "$image"
        for _ in $(seq 1 30); do
            if curl --noproxy '*' -fsS --max-time 1 http://127.0.0.1:8080/health >/dev/null 2>&1; then
                echo "MallReceipts is up on http://127.0.0.1:8080"
                exit 0
            fi
            sleep 0.3
        done
        docker logs "$container" >&2
        echo "Service did not become ready" >&2
        exit 1
        ;;
    seed) docker exec "$container" python seed.py ;;
    reset) docker exec "$container" python seed.py --reset ;;
    demo)
        mkdir -p evidence
        out="evidence/results-$(date -u +%Y%m%dT%H%M%SZ).txt"
        bash demo.sh | tee "$out"
        echo "Saved to $out"
        ;;
    test)
        docker run --rm --mount "type=bind,src=$PWD,dst=/src,readonly" -w /src \
            -e PYTHONDONTWRITEBYTECODE=1 "$image" python -m unittest discover -s tests -v
        ;;
    logs) docker logs "$container" ;;
    down)
        docker rm -f "$container" >/dev/null 2>&1 || true
        echo "Container removed (volume $volume kept)"
        ;;
    *) echo "Unknown command. Run: bash run.sh help" >&2; exit 1 ;;
esac
