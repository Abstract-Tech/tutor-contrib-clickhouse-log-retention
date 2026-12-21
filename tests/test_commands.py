import subprocess
import unittest
from types import SimpleNamespace
from unittest import mock

from click.testing import CliRunner

from tutorclickhouse_log_retention import commands
from tutorclickhouse_log_retention.commands import drop_stale_script, truncate_script


def where_of(script):
    """The SQL WHERE clause as the shell will really see it."""
    line = next(x for x in script.splitlines() if x.startswith("WHERE="))
    return subprocess.run(
        ["sh", "-c", line + '; printf %s "$WHERE"'],
        capture_output=True,
        text=True,
        check=True,
    ).stdout


class ScriptTest(unittest.TestCase):
    def scripts(self):
        return [
            drop_stale_script(False),
            drop_stale_script(True),
            truncate_script(False, ["query_log"]),
            truncate_script(True, []),
        ]

    def test_valid_shell(self):
        for script in self.scripts():
            subprocess.run(["sh", "-n"], input=script, text=True, check=True)

    def test_dry_run_is_default_and_yes_is_explicit(self):
        self.assertIn('if [ "0" != "1" ]', drop_stale_script(False))
        self.assertIn('if [ "1" != "1" ]', drop_stale_script(True))

    def test_only_system_database_and_never_live_tables_dropped(self):
        for script in self.scripts():
            self.assertIn("database = 'system'", where_of(script))
        # DROP only ever runs on names matched by the _log_N pattern
        self.assertIn(
            "match(name, '^[a-z_]+_log_[0-9]+$')", where_of(drop_stale_script(True))
        )
        self.assertNotIn("DROP TABLE", truncate_script(True, []))

    def test_query_log_kept_unless_asked(self):
        self.assertIn(
            "NOT IN ('query_log')", where_of(truncate_script(True, ["query_log"]))
        )
        self.assertIn("NOT IN ('')", where_of(truncate_script(True, [])))

    def test_flag_removed_after_each_statement(self):
        self.assertIn('rm -f "$FLAG"', drop_stale_script(True))


class RunTest(unittest.TestCase):
    def invoke(self, command, args, plugins, rc=0):
        calls = []

        def docker_compose(*argv):
            calls.append(argv)
            return rc

        obj = SimpleNamespace(
            root="/x",
            job_runner=lambda config: SimpleNamespace(docker_compose=docker_compose),
        )
        with mock.patch.object(
            commands.tutor_config, "load", return_value={"PLUGINS": plugins}
        ):
            result = CliRunner().invoke(command, args, obj=obj)
        return result, calls

    def test_execs_in_the_service_of_each_enabled_plugin(self):
        result, calls = self.invoke(
            commands.drop_stale_logs, ["--yes"], ["aspects", "cairn"]
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(
            [c[:3] for c in calls],
            [("exec", "-T", "clickhouse"), ("exec", "-T", "cairn-clickhouse")],
        )

    def test_fails_without_aspects_or_cairn(self):
        result, calls = self.invoke(commands.truncate_logs, [], ["other"])
        self.assertNotEqual(result.exit_code, 0)
        self.assertEqual(calls, [])

    def test_clickhouse_error_gives_non_zero_exit(self):
        result, _ = self.invoke(commands.drop_stale_logs, [], ["aspects"], rc=1)
        self.assertNotEqual(result.exit_code, 0)


if __name__ == "__main__":
    unittest.main()
