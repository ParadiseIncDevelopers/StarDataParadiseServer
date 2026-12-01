"""HIST and local ROW/GTID acceptance on a disposable Classic server."""

import argparse
import json
import re
import subprocess
from pathlib import Path

from .ai_catalog_acceptance import install as install_ai
from .fixture import BASEDIR, BIN, REPOSITORY, SHELL, Fixture, query, require
from .hist_native_acceptance import command, execute


def run_acceptance(fixture, root, mysqlbinlog):
    def bootstrap(instance):
        install_ai(instance, routines_only=False)
        for name in ('tool_catalog.sql', 'action_catalog.sql'):
            execute(instance, (REPOSITORY / 'compatibility/ai' / name).read_text(encoding='utf-8'))
        for name in ('hist_catalog.sql', 'hist_plans.sql', 'hist_events.sql'):
            script = REPOSITORY / 'compatibility/history' / name
            execute(instance, script.read_text(encoding='utf-8'))
        execute(instance, '''
            CREATE SCHEMA hist_fixture;
            CREATE SCHEMA hist_unselected;
            CREATE TABLE hist_fixture.orders (id BIGINT PRIMARY KEY,label TEXT,n BIGINT) ENGINE=InnoDB;
            CREATE TABLE hist_unselected.items (label TEXT) ENGINE=InnoDB;
            CREATE TABLE hist_unselected.parent_item (id INT PRIMARY KEY) ENGINE=InnoDB;
            CREATE TABLE hist_fixture.child_item (id INT PRIMARY KEY, parent_id INT,
                FOREIGN KEY (parent_id) REFERENCES hist_unselected.parent_item(id) ON DELETE CASCADE) ENGINE=InnoDB;
            INSERT INTO hist_unselected.parent_item VALUES (7);
            INSERT INTO hist_fixture.child_item VALUES (8,7);
            INSERT INTO hist_fixture.orders VALUES (99,'predates history',99);
        ''')

    log = root / 'log'
    common = (f'--log-bin={log}', '--gtid-mode=ON', '--enforce-gtid-consistency=ON')
    profile = (*common, '--sdp-ai-sql=ON', '--sdp-ai-actions=ON',
               '--sdp-hist-sql=ON', '--sdp-hist-schemas=hist_fixture',
               '--sdp-hist-local-binlog=ON')
    maintenance = (*common, '--sdp-ai-sql=ON', '--sdp-ai-actions=OFF')
    with fixture.disposable(root / 'server', bootstrap=bootstrap,
                            bootstrap_options=maintenance, server_options=profile) as instance:
        require(query(instance, 'SELECT @@log_bin,@@gtid_mode,@@binlog_format') == '1\tON\tROW',
                'unexpected binary log profile')
        require(query(instance, 'SELECT COUNT(*) FROM hist_fixture.orders') == '1',
                'maintenance/startup changed preexisting source rows')
        require(command(instance, 'log')['revisions'] == [], 'maintenance seeded false revisions')
        require(command(instance, 'status')['capabilities']['apply'] == 1, 'installed Apply not advertised')
        execute(instance, 'DELETE FROM hist_unselected.parent_item WHERE id=7;', '620011')
        require(query(instance, 'SELECT COUNT(*) FROM hist_fixture.child_item') == '1',
                'cross-schema cascade changed a selected table without a revision')
        execute(instance, '''
            ALTER TABLE hist_unselected.items ADD COLUMN description TEXT;
            INSERT INTO hist_unselected.items VALUES ('ordinary write','no primary key');
            START TRANSACTION;
            INSERT INTO hist_fixture.orders VALUES (1,'committed a',10);
            SAVEPOINT remove_middle;
            INSERT INTO hist_fixture.orders VALUES (2,'rolled back savepoint',20);
            ROLLBACK TO SAVEPOINT remove_middle;
            UPDATE hist_fixture.orders SET label='committed b' WHERE id=1;
            COMMIT;
            START TRANSACTION;
            INSERT INTO hist_fixture.orders VALUES (3,'rolled back transaction',30);
            ROLLBACK;
        ''')
        log_document = command(instance, 'log')
        require(len(log_document['revisions']) == 1, 'expected only one selected committed revision')
        revision = log_document['revisions'][0]
        require(revision['change_count'] == 2, 'savepoint changed the committed capture count')
        document = command(instance, 'show', revision['revision'])
        require([change['after']['label']['value'] for change in document['changes']] == ['committed a', 'committed b'],
                'committed journal images differ')
        require(query(instance, 'SELECT GROUP_CONCAT(id ORDER BY id) FROM hist_fixture.orders') == '1,99',
                'rollback or existing data was lost')
        execute(instance, "UPDATE hist_fixture.orders SET label='restore target' WHERE id=1;")
        target = command(instance, 'log')['revisions'][0]['revision']
        plan = json.loads(execute(instance, f"HIST REVERT '{target}' PREVIEW;"))
        require(not plan['conflicts'], 'local ROW revert preview found unexpected conflict')
        receipt, safe_updates = execute(instance, f"""
            SET SESSION sql_safe_updates=ON;
            HIST APPLY '{plan['plan_id']}';
            SELECT @@session.sql_safe_updates;
        """).splitlines()
        require(safe_updates == '1', 'HIST APPLY changed the session safe-update setting')
        applied = json.loads(receipt)
        require(query(instance, 'SELECT label FROM hist_fixture.orders WHERE id=1') == 'committed b',
                'HIST apply under ROW/GTID did not restore the earlier image')
        execute(instance, '''
            CREATE MODEL hist_fixture.model_sql TYPE GENERATIVE PROVIDER OPENAI MODEL 'fixture-only'
                WITH(secret_env='SDP_FIXTURE_KEY');
            CREATE AI CONVERSATION hist_fixture.chat USING MODEL hist_fixture.model_sql
                NO FUNCTIONS AUTO APPEND MESSAGE MEMORY PERSISTENT;
            START AI CONVERSATION hist_fixture.chat;
            APPEND PROMPT 'fixture only, no provider call';
            START TRANSACTION;
            INSERT INTO hist_fixture.orders VALUES (10,'business plus AI',100);
            COMMIT ASYNC;
            FINISH;
        ''')
        shared = command(instance, 'log')['revisions'][0]['revision']
        require(query(instance, "SELECT COUNT(*) FROM sdp_jobs.compute_jobs WHERE job_kind='ai' AND state='queued'") == '1',
                'combined HIST/AI transaction lost its internal AI queue record')
        rows = command(instance, 'show', shared)['changes']
        require(len(rows) == 1 and rows[0]['after']['label']['value'] == 'business plus AI',
                'HIST combined capture included reserved AI/queue catalog data or lost business mutation')
        # Flush the active binary log before reading its committed contents.
        execute(instance, 'FLUSH BINARY LOGS;')
        result = subprocess.run([str(mysqlbinlog), '--base64-output=DECODE-ROWS', '-v',
                                 *map(str, sorted(root.glob('log.[0-9]*')))],
                                env=instance[0], capture_output=True, encoding='utf-8',
                                errors='replace', timeout=60, check=True).stdout
        transactions = re.split(r'(?m)^COMMIT', result)
        require(any('### INSERT INTO `hist_fixture`.`orders`' in transaction and
                    '### INSERT INTO `sdp_hist`.`revisions`' in transaction and
                    revision['revision'] in transaction and 'committed a' in transaction
                    for transaction in transactions),
                'source row and HIST revision missing from the same local binlog transaction')
        require(any('### UPDATE `hist_fixture`.`orders`' in transaction and
                    '### INSERT INTO `sdp_hist`.`revisions`' in transaction and
                    '### UPDATE `sdp_hist`.`receipts`' in transaction and
                    applied['revision'] in transaction for transaction in transactions),
                'applied source row, revision and receipt did not share a binlog transaction')
        require(any('### INSERT INTO `hist_fixture`.`orders`' in transaction and
                    '### INSERT INTO `sdp_hist`.`revisions`' in transaction and
                    '### INSERT INTO `sdp_jobs`.`compute_jobs`' in transaction and shared in transaction
                    for transaction in transactions),
                'AI queue, HIST revision and business write did not share one ROW binlog transaction')
        require('rolled back savepoint' not in result and 'rolled back transaction' not in result,
                'rolled-back source image was written to the binary log')
        print('PASS local ROW/GTID binlog includes source and HIST revision in the same committed transaction', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mysqld', type=Path, required=True)
    parser.add_argument('--mysql', type=Path, default=BIN / 'mysql.exe')
    parser.add_argument('--mysqlbinlog', type=Path, default=BIN / 'mysqlbinlog.exe')
    parser.add_argument('--basedir', type=Path, default=BASEDIR)
    args = parser.parse_args()
    fixture = Fixture(args.mysqld.resolve(strict=True), args.mysql.resolve(strict=True),
                      args.basedir.resolve(strict=True), SHELL, None)
    with fixture.scratch('hist-local-binlog') as root:
        run_acceptance(fixture, root, args.mysqlbinlog.resolve(strict=True))


if __name__ == '__main__':
    main()
