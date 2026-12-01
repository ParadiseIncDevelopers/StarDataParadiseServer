"""Compare native HIST transactions and results through the installed SDK and CLI."""
import argparse
import json
import os
from pathlib import Path
import secrets
import sys

from .dotnet_native_acceptance import native_bridge
from .fixture import BASEDIR, BIN, MIGRATION, REPOSITORY, SHELL, Fixture, query, require, run
from .workbench_native import backend_certificate
from stardataparadise_sdk import Error, NativeJson, connect_native


SCHEMA = 'hist_sdk_fixture'
USER = 'hist_sdk_fixture'
CATALOG = REPOSITORY / 'compatibility/history'


def document(result):
    rows = [row for result_set in result.sets for row in result_set.rows]
    require(len(rows) == 1 and len(rows[0]) == 1, 'Expected one native HIST document')
    value = rows[0][0]
    return value.decode() if isinstance(value, NativeJson) else json.loads(value)


def setup(instance, password):
    environment, classic, _ = instance
    for name in ('hist_catalog.sql', 'hist_plans.sql', 'hist_events.sql'):
        result = run(classic, environment, 60, script=(CATALOG / name).read_text(encoding='utf-8') + '\n')
        require(result.returncode == 0, f'HIST fixture catalog failed in {name}: {result.stderr}')
    result = run(classic, environment, 30, script=f'''
        CREATE DATABASE {SCHEMA};
        CREATE TABLE {SCHEMA}.items(id INT PRIMARY KEY,label VARCHAR(120) CHARACTER SET utf8mb4) ENGINE=InnoDB;
        CREATE USER '{USER}'@'localhost' IDENTIFIED BY '{password}' REQUIRE SSL;
        GRANT SELECT,INSERT,UPDATE ON {SCHEMA}.items TO '{USER}'@'localhost';
        GRANT SELECT ON sdp_hist.identity TO '{USER}'@'localhost';
        GRANT SELECT ON sdp_hist.revisions TO '{USER}'@'localhost';
        GRANT SELECT ON sdp_hist.branches TO '{USER}'@'localhost';
        GRANT SELECT ON sdp_hist.changes TO '{USER}'@'localhost';
        GRANT EXECUTE ON PROCEDURE sdp_hist.command TO '{USER}'@'localhost';
    ''')
    require(result.returncode == 0, f'HIST fixture account setup failed: {result.stderr.replace(password, "<redacted>")}')


def exercise(fixture, root, local_binlog):
    openssl = MIGRATION / 'toolchain/openssl-firedaemon/x64/bin/openssl.exe'
    back = backend_certificate(openssl, root, 'back')
    front = backend_certificate(openssl, root, 'front')
    password = secrets.token_hex(24)
    binlog_options = ()
    hist_binlog_options = ()
    if local_binlog:
        binlog_options = (f'--log-bin={root / "log"}', '--gtid-mode=ON', '--enforce-gtid-consistency=ON')
        hist_binlog_options = ('--sdp-hist-local-binlog=ON',)
    options = (*binlog_options, '--sdp-hist-sql=ON', f'--sdp-hist-schemas={SCHEMA}', *hist_binlog_options)
    with fixture.disposable(root / 'server', tls_dir=back, server_options=options,
                            bootstrap_options=(*binlog_options, '--sdp-hist-sql=OFF'),
                            bootstrap=lambda instance: setup(instance, password)) as instance:
        environment, classic, _ = instance
        if local_binlog:
            require(query(instance, 'SELECT @@log_bin,@@gtid_mode,@@binlog_format;') == '1\tON\tROW',
                    'Expected the standalone ROW/GTID profile')
        port = next(arg.partition('=')[2] for arg in classic if arg.startswith('--port='))
        server_uuid, version = query(instance, 'SELECT @@server_uuid,@@version;').split('\t')
        bridge = [sys.executable, '-B', str(REPOSITORY / 'compatibility/wire_v1/service.py'), '--port', '0',
                  '--cert', str(front / 'server.pem'), '--key', str(front / 'server.key'),
                  '--mysql-port', port, '--mysql-ca', str(back / 'ca.pem'), '--mysql-uuid', server_uuid,
                  '--product-version', version.removesuffix('-StarDataParadise'), '--schema', SCHEMA, '--native-sql']
        bridge_environment = environment.copy()
        bridge_environment['PYTHONPATH'] = os.pathsep.join((str(MIGRATION / 'wire-v1/dependencies'),
                                                           environment.get('PYTHONPATH', ''))).rstrip(os.pathsep)
        with native_bridge(bridge, bridge_environment, root) as gateway:
            with connect_native(port=gateway, user=USER, password=password, ca_file=str(front / 'ca.pem'),
                                tls_name='localhost', timeout=45, autocommit=True) as connection:
                status = document(connection.execute('HIST STATUS'))
                require(status['capabilities']['log'], 'Engine did not advertise HIST LOG')
                connection.begin()
                connection.execute('INSERT INTO items VALUES (?,?)', (1, 'İlk sürüm'))
                connection.execute('UPDATE items SET label=? WHERE id=?', ('İkinci sürüm', 1))
                connection.commit()
                log = document(connection.execute('HIST LOG LIMIT ?', (10,)))
                require(log == json.loads(query(instance, 'HIST LOG LIMIT 10;')), 'SDK and CLI history logs differ')
                revisions = log['revisions']
                require(len(revisions) == 1 and revisions[0]['change_count'] == 2, 'Commit did not publish exactly one revision')
                revision = revisions[0]['revision']
                detail = document(connection.execute('HIST SHOW ?', (revision,)))
                require(detail == json.loads(query(instance, f"HIST SHOW '{revision}';")), 'SDK and CLI history details differ')
                latest = max(detail['changes'], key=lambda change: change['ordinal'])
                require(latest['after']['label']['value'] == 'İkinci sürüm', 'UTF-8 row image lost')
                connection.begin()
                connection.execute('UPDATE items SET label=? WHERE id=?', ('Geri alınan işlem', 1))
                connection.rollback()
                require(document(connection.execute('HIST LOG LIMIT ?', (10,))) == log, 'Rollback published a revision')
                try:
                    connection.execute('HIST SHOW ?', ('f' * 32,))
                except Error as error:
                    require(error.code == 620009 and error.native_errno == 62009 and error.sqlstate == '45000',
                            'SDK lost native HIST error identity')
                else:
                    raise RuntimeError('Missing revision was accepted')
        require(query(instance, f'SELECT label FROM {SCHEMA}.items WHERE id=1;') == 'İkinci sürüm', 'Rollback changed source data')
        print('PASS installed Python SDK and Classic CLI: same TLS HIST LOG/SHOW, UTF-8 images, COMMIT/ROLLBACK and error identity', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mysqld', type=Path, required=True)
    parser.add_argument('--mysql', type=Path, default=BIN / 'mysql.exe')
    parser.add_argument('--basedir', type=Path, default=BASEDIR)
    parser.add_argument('--local-binlog', action='store_true', help='Use the standalone ROW/GTID profile')
    args = parser.parse_args()
    fixture = Fixture(args.mysqld.resolve(strict=True), args.mysql.resolve(strict=True),
                      args.basedir.resolve(strict=True), SHELL, None)
    with fixture.scratch('hist-sdk') as scratch:
        exercise(fixture, scratch, args.local_binlog)


if __name__ == '__main__':
    main()
