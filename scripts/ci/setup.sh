#!/usr/bin/env bash
# What the tests and mutation tests need on a GitHub runner: a bench with the Frappe and Frappe CRM versions the
# Dockerfile ships, MariaDB and Redis as in compose.yaml, this checkout's adm_crm and new test sites. It needs a
# network. What it starts is reached over Unix sockets, so the tests work with the network off.
set -euo pipefail

bench=$HOME/adm-crm-bench
services=/tmp/adm-crm-services
repo=$PWD

sudo apt-get update
sudo apt-get install -y libmariadb-dev mariadb-client pkg-config libgl1 libglib2.0-0
pipx install uv==0.14.0
npm ci --ignore-scripts --no-audit --no-fund

mkdir -p "$services/mariadb" "$services/redis"
# The user that both images run their server as.
sudo chown 999 "$services/mariadb" "$services/redis"
# The databases are thrown away afterwards, so they stay in memory.
docker run -d --name adm-crm-mariadb --network none -v "$services/mariadb:/run/mysqld" --tmpfs /var/lib/mysql \
	-e MARIADB_ROOT_PASSWORD=root mariadb:11.8 \
	--character-set-server=utf8mb4 --collation-server=utf8mb4_unicode_ci \
	--skip-character-set-client-handshake --innodb-snapshot-isolation=OFF --innodb-flush-log-at-trx-commit=0
docker run -d --name adm-crm-redis --network none -v "$services/redis:/sockets" redis:8.6-alpine \
	redis-server --port 0 --unixsocket /sockets/redis.sock --unixsocketperm 777 --save ''
timeout 180 sh -c 'until docker exec adm-crm-mariadb healthcheck.sh --connect --innodb_initialized; do sleep 1; done'

mkdir -p "$bench/apps" "$bench/sites" "$bench/logs"
git clone -q --depth 1 --branch v16.65.0 https://github.com/frappe/frappe "$bench/apps/frappe"
git clone -q --depth 1 --branch v16.9.0 https://github.com/frappe/crm "$bench/apps/crm"
ln -s "$repo/apps/adm_crm" "$bench/apps/adm_crm"
uv venv -q --python 3.14 "$bench/env"
uv pip install -q --python "$bench/env/bin/python" -e "$bench/apps/frappe" -e "$bench/apps/crm" -e "$bench/apps/adm_crm" \
	unittest-xml-reporting==3.2.0 hypothesis==6.179.0 coverage==7.18.1
uv venv -q --python 3.14 "$bench/mutation"
uv pip install -q --python "$bench/mutation/bin/python" cosmic-ray==8.10.0

printf 'frappe\ncrm\nadm_crm\n' > "$bench/sites/apps.txt"
redis=unix://$services/redis/redis.sock
cat > "$bench/sites/common_site_config.json" <<JSON
{"db_socket": "$services/mariadb/mysqld.sock", "redis_cache": "$redis", "redis_queue": "$redis", "redis_socketio": "$redis"}
JSON

cd "$bench/sites"
frappe() { "$bench/env/bin/python" -m frappe.utils.bench_helper frappe "$@"; }
# The tests and the mutation tests use all four at once.
make_site() {
	local site=$1
	frappe new-site "test$site.localhost" --db-socket="$services/mariadb/mysqld.sock" \
		--mariadb-user-host-login-scope=localhost --db-root-username=root --db-root-password=root \
		--admin-password=admin --install-app crm --install-app adm_crm > "$bench/logs/site$site.log" 2>&1
	frappe --site "test$site.localhost" set-config --parse allow_tests True
}
jobs=()
for site in 1 2 3 4; do
	make_site "$site" &
	jobs+=("$!")
done
for site in 1 2 3 4; do
	wait "${jobs[site - 1]}" || { cat "$bench/logs/site$site.log"; exit 1; }
done
