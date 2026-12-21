"""`tutor local do` commands to remove ClickHouse system logs by hand.

Both are a dry run unless --yes is given, and both only touch the `system` database.

  clickhouse-drop-stale-logs   DROP the renamed copies system.<name>_log_N that ClickHouse
                               leaves behind when the TTL is first applied. Nothing reads
                               or writes them.
  clickhouse-truncate-logs     TRUNCATE the live system.*_log tables, for a disk that cannot
                               wait for the TTL. query_log is kept unless asked for.

The SQL runs inside the running ClickHouse container (`docker compose exec`), with the
container's own CLICKHOUSE_USER / CLICKHOUSE_PASSWORD (default user when unset), so no
password passes through Tutor. ClickHouse refuses to drop or truncate a table above 50 GB
(max_table_size_to_drop); for that one statement the script creates the `force_drop_table`
flag file and removes it again straight after, success or not.
"""

import shlex
import typing as t

import click
from tutor import config as tutor_config

# plugin enabled in Tutor -> compose service that runs its ClickHouse
SERVICES = {"aspects": "clickhouse", "cairn": "cairn-clickhouse"}

# system.<name>_log_N: ClickHouse's renamed copy of a log table (never a live one)
STALE_WHERE = "database = 'system' AND match(name, '^[a-z_]+_log_[0-9]+$')"
# live system log tables that hold data, minus the names to keep
LIVE_WHERE = (
    "database = 'system' AND endsWith(name, '_log') AND engine LIKE '%MergeTree'"
    " AND total_bytes > 0 AND name NOT IN ({keep})"
)

_PRELUDE = """\
set -eu
FLAG=/var/lib/clickhouse/flags/force_drop_table
ch() {
  clickhouse-client --user "${CLICKHOUSE_USER:-default}" --password "${CLICKHOUSE_PASSWORD:-}" \
    --history_file /tmp/ch_history "$@"
}
# one statement with the 50 GB guard lifted; the flag never outlives the statement
big() {
  mkdir -p /var/lib/clickhouse/flags && chmod 777 /var/lib/clickhouse/flags \
    && touch "$FLAG" && chmod 666 "$FLAG"
  rc=0
  ch --query "$1" || rc=$?
  rm -f "$FLAG"
  return $rc
}
"""

_BODY = """\
WHERE={where}
names=$(ch --query "SELECT name FROM system.tables WHERE $WHERE ORDER BY name")
if [ -z "$names" ]; then
  echo "Nothing to do: {nothing}."
  exit 0
fi
ch --format PrettyCompactNoEscapes --query \
  "SELECT name, formatReadableSize(total_bytes) AS size FROM system.tables WHERE $WHERE ORDER BY total_bytes DESC"
total=$(ch --query "SELECT formatReadableSize(ifNull(sum(total_bytes), 0)) FROM system.tables WHERE $WHERE")
count=$(echo "$names" | wc -l)
if [ "{yes}" != "1" ]; then
  echo "Dry run: $count table(s), $total. Nothing changed. Run again with --yes to {verb} them."
  exit 0
fi
for name in $names; do
  echo "{statement} system.$name"
  big "{statement} system.$name {suffix}"
done
echo "Done: $count table(s) {done}, about $total freed."
"""


def drop_stale_script(yes: bool) -> str:
    return _PRELUDE + _BODY.format(
        where=shlex.quote(STALE_WHERE),
        nothing="no stale system log tables (<name>_log_N)",
        yes="1" if yes else "0",
        verb="drop",
        statement="DROP TABLE",
        suffix="SYNC",
        done="dropped",
    )


def truncate_script(yes: bool, keep: t.Sequence[str]) -> str:
    keep_sql = ", ".join("'" + name.replace("'", "") + "'" for name in keep) or "''"
    return _PRELUDE + _BODY.format(
        where=shlex.quote(LIVE_WHERE.format(keep=keep_sql)),
        nothing="no live system log table holds data",
        yes="1" if yes else "0",
        verb="truncate",
        statement="TRUNCATE TABLE",
        suffix="",
        done="truncated",
    )


def _run(script: str) -> None:
    context = click.get_current_context().obj
    config = tutor_config.load(context.root)
    runner = context.job_runner(config)
    if not hasattr(runner, "docker_compose"):
        raise click.ClickException(
            "Only for `tutor local` and `tutor dev`, not Kubernetes."
        )
    raw = config.get("PLUGINS")
    plugins = raw if isinstance(raw, list) else []
    services = [svc for plugin, svc in SERVICES.items() if plugin in plugins]
    if not services:
        raise click.ClickException(
            "Neither the aspects nor the cairn plugin is enabled."
        )
    for service in services:
        click.echo(f"== {service}")
        if runner.docker_compose("exec", "-T", service, "sh", "-c", script):
            raise click.ClickException(
                f"{service}: ClickHouse command failed, see above."
            )


@click.command(
    name="clickhouse-drop-stale-logs",
    help="Drop system.<name>_log_N, the copies ClickHouse keeps after the TTL is applied.",
)
@click.option("--yes", is_flag=True, help="Drop them. Without it, only list them.")
def drop_stale_logs(yes: bool) -> t.List[t.Tuple[str, str]]:
    _run(drop_stale_script(yes))
    return []  # the work is done above; Tutor's `do` wrapper expects a list of jobs


@click.command(
    name="clickhouse-truncate-logs",
    help="Empty the live system.*_log tables now, without waiting for the TTL.",
)
@click.option("--yes", is_flag=True, help="Truncate them. Without it, only list them.")
@click.option(
    "--include-query-log",
    is_flag=True,
    help="Also empty system.query_log, which the Aspects dashboards read.",
)
def truncate_logs(yes: bool, include_query_log: bool) -> t.List[t.Tuple[str, str]]:
    _run(truncate_script(yes, [] if include_query_log else ["query_log"]))
    return []
