#!/bin/bash
# Runs only trusted orchestration here. PR files arrive on stdin inside the offline container.
set -euo pipefail
test "$(hostname -s)" = lima-dify-ci
test -z "${DOCKER_HOST:-}"
cd "$HOME/work"
opt=(--rm --network none --cap-drop ALL --security-opt=no-new-privileges --read-only --memory=3500m --cpus=4 --pids-limit=128 -u 65534:65534 --tmpfs /tmp:rw,exec,nosuid,size=800m,mode=1777 -e HOME=/tmp -e CI=true -i)
case "$1" in
  web)
    for dir in node_modules web/node_modules cli/node_modules packages/*/node_modules e2e/node_modules sdks/nodejs-client/node_modules;do
      [[ -d "$dir" && ! -L "$dir" ]] || continue
      opt+=(-v "$PWD/$dir:/deps/$dir:ro")
    done
    ;;
  go)
    opt+=(-e GOPROXY=off -e GOSUMDB=off -e CGO_ENABLED=0 -e GOCACHE=/tmp/cache -e GOPATH=/tmp/go -e GOMODCACHE=/modules -v "$HOME/go/pkg/mod:/modules:ro")
    ;;
  *) exit 64 ;;
esac
container="pr-ci-$$"
trap 'docker rm -f "$container" >/dev/null 2>&1 || true' EXIT
docker run --name "$container" "${opt[@]}" --entrypoint bash node:24-bookworm-slim -e -o pipefail -c '
  mkdir /tmp/repo
  cd /tmp/repo
  tar xf - --no-same-owner
  if [[ $1 == go ]]; then
    cd dify-agent-runtime
    export PATH=/modules/golang.org/toolchain@v0.0.1-go1.26.0.linux-arm64/bin:$PATH
    go test -count=1 ./...
    exit
  fi
  for dir in /deps/node_modules /deps/web/node_modules /deps/cli/node_modules /deps/packages/*/node_modules /deps/e2e/node_modules /deps/sdks/nodejs-client/node_modules;do
    [[ -d "$dir" ]] || continue
    mkdir -p "$(dirname "${dir#/deps/}")"
    target=${dir#/deps/}
    mkdir -p "$target"
    (cd "$dir" && tar cf - --exclude=.pnpm --exclude=.vite --exclude=.vite-temp --exclude=.cache .) | tar xf - -C "$target" --no-same-owner
    if [[ -d "$dir/.pnpm" ]]; then ln -s "$dir/.pnpm" "$target/.pnpm"; fi
  done
  export PATH="$PWD/node_modules/.bin:$PATH"
  shift
  for suite in "$@";do
    case "$suite" in
      web)
        (cd packages/openapi-content-mapper && vp pack)
        mapfile -d "" -t changed < .ci-input
        if (( ${#changed[@]} )); then
          specs=() sources=()
          for file in "${changed[@]}"; do
            case "$file" in
              *.spec.*|*.test.*) specs+=("./$file") ;;
              *) sources+=("./$file") ;;
            esac
          done
          if (( ${#specs[@]} )); then (cd web && vp test run --project unit --maxWorkers=1 "${specs[@]}"); fi
          if (( ${#sources[@]} )); then
            (cd web && vp test related --run --project unit --silent=passed-only --maxWorkers=2 "${sources[@]}")
          fi
        else
          (cd web && vp test run --project unit --maxWorkers=1 --reporter=minimal)
        fi ;;
      sdk) (cd sdks/nodejs-client && vp test run --maxWorkers=1) ;;
      cli) (cd cli && vp test run --maxWorkers=1) ;;
      ui) (cd packages/dify-ui && vp test run --project unit --maxWorkers=1) ;;
      e2e) (cd e2e && vp test run --maxWorkers=1) ;;
    esac
  done
' run "$@"
