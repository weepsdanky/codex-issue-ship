#!/usr/bin/env bash
# Only in the dedicated Lima guest, using a trusted main snapshot.
set -euo pipefail
test "$(hostname -s)" = lima-dify-ci
test -z "${DOCKER_HOST:-}"
source "$HOME/ci.env"
root="$HOME/work"
if [[ "$1" == release-web ]]; then root="$HOME/release-web"; fi
cd "$root"
export CI=true UV_PYTHON=3.13 UV_HTTP_TIMEOUT=35 UV_HTTP_RETRIES=4 UV_CONCURRENT_DOWNLOADS=5
export UV_LINK_MODE=hardlink UV_FROZEN=1 VITEST_MAX_WORKERS=2 PYTEST_XDIST_AUTO_NUM_WORKERS=2
export STORAGE_TYPE=opendal OPENDAL_SCHEME=fs OPENDAL_FS_ROOT=/tmp/dify-storage
export PATH="$PWD/node_modules/.bin:$HOME/.local/bin:$PATH"
export NODE_OPTIONS=--max-old-space-size=3072 RAYON_NUM_THREADS=2 NEXT_TELEMETRY_DISABLED=1 TURBO_CONCURRENCY=2 GOMAXPROCS=2
export E2E_ADMIN_EMAIL=e2e-admin@example.com E2E_ADMIN_NAME="E2E Admin"
export E2E_ADMIN_PASSWORD=E2eAdmin12345 E2E_INIT_PASSWORD=E2eInit12345
export RUNNER_TEMP="$HOME/tmp-ci"
if [[ "$1" == release-web ]]; then export RUNNER_TEMP="$root/.tmp"; fi
mkdir -p "$RUNNER_TEMP" test-results
task=$1
if [[ "$task" == release-web ]]; then
  git init -q -b main
  git add -f -- .
  git -c user.name=CI -c user.email=local@example.invalid -c core.hooksPath=/dev/null commit -qm "Trusted main web build"
  pnpm install --offline --frozen-lockfile
  task=e2e-build
fi
arg=${2:-1}
run_step(){
  local cmd
  cmd=$(python3 "$HOME/guest_step.py" "$1" "$2" "$3" "$arg" "$arg") || return 1
  bash -euo pipefail -c "$cmd"
}
prepare_db(){
  engine=$1
  cp docker/envs/middleware.env.example docker/middleware.env
  cp api/.env.example api/.env
  export COMPOSE_PROJECT_NAME=difyci
  export PGDATA_HOST_VOLUME="$RUNNER_TEMP/pg-$arg" MYSQL_HOST_VOLUME="$RUNNER_TEMP/mysql-$arg" REDIS_HOST_VOLUME="$RUNNER_TEMP/redis"
  local service=db_postgres
  if [[ "$engine" == mysql ]]; then
    service=db_mysql
    export MYSQL_IMAGE="mysql:$arg"
    sed -i 's/DB_TYPE=postgresql/DB_TYPE=mysql/;s/DB_HOST=db_postgres/DB_HOST=db_mysql/;s/DB_PORT=5432/DB_PORT=3306/;s/DB_USERNAME=postgres/DB_USERNAME=mysql/' docker/middleware.env
    sed -i 's/DB_TYPE=postgresql/DB_TYPE=mysql/;s/DB_PORT=5432/DB_PORT=3306/;s/DB_USERNAME=postgres/DB_USERNAME=root/' api/.env
  else
    export POSTGRES_IMAGE="postgres:$arg-alpine"
  fi
  compose=(docker compose -f docker/docker-compose.middleware.yaml)
  if [[ "$engine" == mysql ]]; then compose+=(--profile mysql); fi
  trap cleanup EXIT
  "${compose[@]}" down -v --remove-orphans
  sudo rm -rf -- "$PGDATA_HOST_VOLUME" "$MYSQL_HOST_VOLUME" "$REDIS_HOST_VOLUME"
  "${compose[@]}" up -d --wait --wait-timeout 150 "$service" redis
  if [[ "$engine" == mysql ]]; then
    for i in {1..60}; do
      if "${compose[@]}" exec -T db_mysql mysql -uroot -pdifyai123456 -e 'SELECT 1' >/dev/null 2>&1; then return; fi
      sleep 1
    done
    return 1
  fi
}
cleanup(){
  "${compose[@]}" down -v --remove-orphans
  rm -f api/.env docker/middleware.env
  sudo rm -rf -- "$PGDATA_HOST_VOLUME" "$MYSQL_HOST_VOLUME" "$REDIS_HOST_VOLUME"
}
# Keep the source fingerprint identical in setup.ts and all browser shards.
case "$task" in
  e2e-build|chromium|webkit|accessibility|external)
    export COMPOSE_PROJECT_NAME=dify-ci-e2e
    # The compose init container creates root-owned files. Only fix the four
    # disposable paths reset by e2e/scripts/setup.ts on the dedicated guest.
    for data in docker/volumes/{db/data,plugin_daemon,redis/data,weaviate}; do
      if [[ -d "$data" ]]; then sudo chown -Rh "$(id -u):$(id -g)" "$data"; fi
    done
    git restore -- web/next.config.ts web/package.json docker/docker-compose.middleware.yaml
    trap 'git -C "$root" restore -- web/next.config.ts web/package.json docker/docker-compose.middleware.yaml' EXIT
    sed -i 's/"build": "next build"/"build": "env -u NEXT_PUBLIC_API_PREFIX -u NEXT_PUBLIC_PUBLIC_API_PREFIX -u NEXT_PUBLIC_ENABLE_AGENT_V2 next build --webpack"/' web/package.json
    grep -q '"build": "env -u NEXT_PUBLIC_API_PREFIX -u NEXT_PUBLIC_PUBLIC_API_PREFIX -u NEXT_PUBLIC_ENABLE_AGENT_V2 next build --webpack"' web/package.json
    sed -i '/^const nextConfig: NextConfig = {/a\  experimental: { cpus: 1, webpackBuildWorker: true, webpackMemoryOptimizations: true },' web/next.config.ts
    if [[ -n "${HTTPS_PROXY:-}" && "$HTTPS_PROXY" != *@* && "${HTTP_PROXY:-}" != *@* ]]; then
      # Only propagate a credential-free proxy to the plugin installer inside the VM.
      sed -i '/^  plugin_daemon:$/,/^  [^ ]/ { /^    environment:$/a\      HTTPS_PROXY: ${HTTPS_PROXY:-}\n      HTTP_PROXY: ${HTTP_PROXY:-}\n      NO_PROXY: ${NO_PROXY:-localhost,127.0.0.1},host.docker.internal,api,plugin_daemon
      }' docker/docker-compose.middleware.yaml
    fi
    if [[ "$1" == release-web ]]; then
      sed -i '/^  webpack(config) {/a\    config.cache = false' web/next.config.ts
    fi
    export NODE_OPTIONS=--max-old-space-size=4608
    ;;
esac
case "$task" in
  tools) node --test .github/actions/wait-e2e-web-build/*.test.cjs .github/scripts/knowledge-deploy-gates.test.cjs ;;
  api-deps)
    unset UV_FROZEN
    uv lock --project api --check
    uv sync --project api --dev --group evaluation --locked
    ;;
  web-deps)
    pnpm install --frozen-lockfile --network-concurrency=6
    vp --version ;;
  agent)
    cd dify-agent
    unset UV_FROZEN
    uv lock --check
    uv sync --extra server --dev --locked
    uv run --no-sync pytest --junitxml=../test-results/agent.xml ;;
  pg|mysql)
    # Match db-migration-test.yml. Offline SQL runs before installing a database-specific .env.
    rm -f api/.env
    if [[ "$arg" == 15 || "$arg" == 8.0 ]]; then
      uv run --no-sync --directory api flask db upgrade 'base:head' --sql > /dev/null
      uv run --no-sync --directory api flask db downgrade 'head:base' --sql > /dev/null
    fi
    prepare_db "$task"
    if [[ "$task" == mysql ]]; then
      (cd api && uv run --no-sync --env-file .env flask --app app.py upgrade-db)
      run_step db-compatibility-matrix mysql-compatibility 'api/tests/mysql_integration_tests'
    else
      uv run --no-sync --directory api flask upgrade-db
    fi ;;
  pg-containers)
    export TEST_POSTGRES_IMAGE="postgres:$arg-alpine"
    # The fixture uses a 2 GiB tmpfs per worker. Recreate the fixtures between file shards.
    command=$(python3 "$HOME/guest_step.py" db-compatibility-matrix postgres-compatibility api/tests/e2e_tests/containers 1 "$arg")
    failed=0
    for shard in 1 2 3; do
      list="$RUNNER_TEMP/pg-$arg-$shard.txt"
      uv run --project api --no-sync python api/dev/pytest_sharding.py --shard-index "$shard" --shard-total 3 api/tests/e2e_tests/containers > "$list"
      cmd="${command/api\/tests\/e2e_tests\/containers/@$list}"
      bash -euo pipefail -c "${cmd/integration.xml/integration-$shard.xml}" || failed=1
    done
    exit "$failed" ;;
  mysql-containers)
    export TEST_DB_TYPE=mysql TEST_MYSQL_IMAGE="mysql:$arg"
    run_step db-compatibility-matrix mysql-compatibility 'api/tests/e2e_tests/containers' ;;
  api-plan)
    curl -fsSL --max-time 15 https://raw.githubusercontent.com/langgenius/dify-test-infra/generated-stats/stats/test-times.json -o unit-test-durations.json || rm -f unit-test-durations.json
    run_step api-tests api-unit-plan 'api/dev/pytest_sharding.py' ;;
  api-unit) run_step api-tests api-unit '--file-shard-plan' ;;
  controllers) run_step api-tests api-controllers 'api/tests/unit_tests/controllers' ;;
  api-integration)
    # containers are exercised in the six matrix jobs, run both remaining middleware suites here.
    cmd=$(python3 "$HOME/guest_step.py" api-tests api-integration --start-middleware 1 1)
    bash -euo pipefail -c "${cmd/api\/tests\/e2e_tests\/containers/}" ;;
  api-style)
    uv run --no-sync --directory api --dev lint-imports
    uv run --no-sync --project api python api/dev/lint_response_contracts.py --fail-on-mismatch
    uv run --no-sync --project api python api/dev/generate_billing_client.py --check
    uv run --no-sync --project api python scripts/check_no_spec_mock.py
    uv run --no-sync --project api dotenv-linter ./api/.env.example ./web/.env.example ;;
  api-types) make type-check-core ;;
  type-coverage)
    uv run --directory api --no-sync --dev pyrefly report > "$RUNNER_TEMP/pyrefly.json"
    test -s "$RUNNER_TEMP/pyrefly.json" ;;
  api-guards)
    base=$(git rev-parse --verify HEAD^) || exit 78
    failed=0
    for guard in scripts/check_no_new_*.py; do
      uv run --project api --no-sync python "$guard" --base-rev "$base" || failed=1
    done
    exit "$failed" ;;
  knowledge-vectors)
    unset UV_FROZEN
    uv sync --project api --locked --dev --group vdb-qdrant --group vdb-elasticsearch --group vdb-weaviate
    python3 "$HOME/guest_step.py" knowledge-fs-ci vector-backends services 1 1 > "$RUNNER_TEMP/vectors.json"
    compose=(docker compose -p dify-ci-knowledge -f "$RUNNER_TEMP/vectors.json")
    trap '"${compose[@]}" down -v --remove-orphans' EXIT
    "${compose[@]}" up -d --wait --wait-timeout 210
    run_step knowledge-fs-ci vector-backends 'Wait for Weaviate readiness'
    export QDRANT_URL=http://localhost:6333 QDRANT_GRPC_ENABLED=false KNOWLEDGE_FS_VECTOR_INTEGRATION=1 DEPLOYMENT_EDITION=COMMUNITY
    export ELASTICSEARCH_HOST=localhost ELASTICSEARCH_PORT=9200 WEAVIATE_ENDPOINT=http://localhost:8080 WEAVIATE_GRPC_ENDPOINT=grpc://localhost:50051
    run_step knowledge-fs-ci vector-backends 'Exercise real write, retry, filtered search, isolation and deletion' ;;
  agent-style) make -C dify-agent check && make -C dify-agent typecheck ;;
  knowledge)
    unset UV_FROZEN
    export COVERAGE_FILE="$RUNNER_TEMP/dify-knowledge-fs.coverage" GITHUB_EVENT_NAME=workflow_dispatch GITHUB_REF=refs/heads/main
    KNOWLEDGE_FS_COVERAGE_BASE=$(git rev-parse --verify HEAD^ 2>/dev/null || true)
    export KNOWLEDGE_FS_COVERAGE_BASE
    failed=0
    for step in 'Verify Dify dependency lock' 'Install Dify contract dependencies' 'Verify pinned KnowledgeFS contract' 'Collect Dify KnowledgeFS gate targets' 'Lint Dify KnowledgeFS integration' 'Type-check Dify KnowledgeFS integration' 'Test Dify KnowledgeFS unit surface' 'Enforce Dify KnowledgeFS focused coverage' 'Verify Dify KnowledgeFS contract' 'Verify Dify Agent dependency lock' 'Install Dify Agent gate dependencies'; do
      echo "$step"
      run_step knowledge-fs-ci quality "$step" || failed=1
    done
    for step in 'Lint Dify Agent KnowledgeFS integration' 'Type-check Dify Agent KnowledgeFS integration' 'Test Dify Agent KnowledgeFS integration'; do
      cmd=$(python3 "$HOME/guest_step.py" knowledge-fs-ci quality "$step" 1 1)
      (cd dify-agent && bash -euo pipefail -c "$cmd") || failed=1
    done
    exit "$failed" ;;
  sandbox) cd dify-agent-runtime; go test -race -count=1 ./... ;;
  sandbox-integration)
    cd dify-agent-runtime
    trap 'make integration-down' EXIT
    make integration-up
    make integration-test ;;
  sdk) cd sdks/nodejs-client; pnpm test; pnpm build
    node --input-type=module -e "import { access } from 'node:fs/promises'; import 'dify-client'; await access('dist/index.d.ts')" ;;
  cli-e2e)
    cd cli
    pnpm tree:gen
    pnpm run test:e2e:local --run ;;
  cli)
    (cd packages/dev-proxy && pnpm test --run --maxWorkers=1)
    cd cli
    node scripts/release-naming.mjs validate
    # The CLI registers a second disposable HTTP dispatcher when a machine proxy is set.
    # Keep proxy configuration for package installs and other lanes, not the mocked HTTP suite.
    env -u HTTP_PROXY -u http_proxy -u HTTPS_PROXY -u https_proxy -u ALL_PROXY -u all_proxy pnpm run ci ;;
  web-unit) cd web; vp test run --project unit --reporter=minimal --maxWorkers=2 --shard="$arg/4" ;;
  web-browser) cd web; vp test run --project browser --silent=passed-only --maxWorkers=2 --shard="$arg/2" ;;
  ui) cd packages/dify-ui; vp test run --project unit --browser.trace=off --silent=passed-only; vp run test:visual -- --browser.trace=off; vp pack; git diff --exit-code -- package.json ;;
  docs) cd packages/dify-ui-docs; vp test run; vp build; vp run test:static; vp run export:package-docs ;;
  web-knip)
    failed=0
    for step in knip knip:cycles knip:production knip:production-unused-check; do vp run "$step" || failed=1; done
    exit "$failed" ;;
  web-style) cd web; vp run i18n:check-types; vp run gen-doc-paths; vp run lint:browser-spec-policy; vp run lint:tss ;;
  ts-style)
    failed=0
    vp run -w check || failed=1
    vp run -r type-check || failed=1
    vp run @dify/tooling#test run || failed=1
    if base=$(git rev-parse --verify HEAD^ 2>/dev/null); then
      node ./packages/tooling/scripts/audit-inline-suppressions.ts --base "$base" || failed=1
    fi
    exit "$failed" ;;
  e2e-support) cd e2e; vp run check:scenarios; vp run test:unit ;;
  browsers)
    cd e2e
    if test -f "$HOME/browser-os-ready"; then
      vp exec playwright install --only-shell chromium webkit
    else
      vp run e2e:install:ci:chromium
      vp run e2e:install:ci:webkit
      touch "$HOME/browser-os-ready"
    fi ;;
  e2e-build)
    (cd e2e && taskset -c 0,1 vp run e2e:web:build)
    rm -rf web/.next/cache/webpack
    sudo fstrim / || true ;;
  chromium) cd e2e; vp run e2e:full -- --shard "$arg/3" ;;
  webkit) cd e2e; E2E_BROWSER=webkit vp run e2e:full -- --tags '@browser-smoke' ;;
  accessibility) cd e2e; vp run e2e:accessibility:aa ;;
  external)
    test -s "$HOME/external.env" || exit 78
    source "$HOME/external.env"
    test -n "${E2E_MODEL_PROVIDER_CREDENTIALS_JSON:-}" || exit 78
    cd e2e; vp run e2e:post-merge ;;
  vdb)
    uv run --no-sync --project api pytest --start-vdb --vdb-services "$arg" --timeout 180 "api/providers/vdb/vdb-${3:-$arg}/tests/e2e_tests" ;;
  *) exit 64 ;;
esac
