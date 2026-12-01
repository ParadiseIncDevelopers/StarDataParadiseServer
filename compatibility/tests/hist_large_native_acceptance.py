"""Real binary-prepared accepted UTF-8 journal sizes and overflow rollback."""
import argparse
import hashlib
from pathlib import Path
import sys
import time

from .fixture import BASEDIR,BIN,MIGRATION,REPOSITORY,SHELL,Fixture,query,require
from .hist_native_acceptance import execute

sys.path.insert(1,str(MIGRATION/'wire-v1/dependencies'))
import mysql.connector


def exercise(instance):
    execute(instance,(REPOSITORY/'compatibility/history/hist_catalog.sql').read_text(encoding='utf-8'))
    execute(instance,'CREATE DATABASE hist_large_fixture;CREATE TABLE hist_large_fixture.items(id BIGINT PRIMARY KEY,label LONGTEXT CHARACTER SET utf8mb4) ENGINE=InnoDB;')
    arguments={value[2:].split('=',1)[0]:value.split('=',1)[1] for value in instance[1] if value.startswith('--') and '=' in value}
    connection=mysql.connector.connect(host='127.0.0.1',port=int(arguments['port']),user='root',password='',
        ssl_ca=arguments['ssl-ca'],ssl_verify_cert=True,use_pure=True,autocommit=True)
    try:
        for identity,characters in ((1,600000),(2,1300000)):
            before=query(instance,'SELECT COUNT(*) FROM sdp_hist.revisions')
            text='ü'*characters
            expected=hashlib.sha256(text.encode('utf-8')).hexdigest()
            started=time.monotonic()
            cursor=connection.cursor(prepared=True)
            try:
                cursor.execute('INSERT INTO hist_large_fixture.items VALUES(?,?)',(identity,text))
            except mysql.connector.Error as failure:
                source_rolled_back=query(instance,f'SELECT COUNT(*) FROM hist_large_fixture.items WHERE id={identity}')=='0'
                history_unchanged=query(instance,'SELECT COUNT(*) FROM sdp_hist.revisions')==before
                print(f'FAIL accepted UTF8 size={characters*2} native_errno={failure.errno}; source_rollback={source_rolled_back}, history_unchanged={history_unchanged}',flush=True)
                raise
            finally:
                cursor.close()
            require(query(instance,f'SELECT OCTET_LENGTH(label),SHA2(label,256) FROM hist_large_fixture.items WHERE id={identity}')==str(characters*2)+'\t'+expected,
                    'native source UTF8 bytes changed')
            journal=query(instance,"SELECT SHA2(UNHEX(JSON_UNQUOTE(JSON_EXTRACT(after_image,'$.label.hex'))),256),SHA2(JSON_UNQUOTE(JSON_EXTRACT(after_image,'$.label.value')),256) FROM sdp_hist.changes ORDER BY revision,ordinal")
            require(expected+'\t'+expected in journal.splitlines(),'accepted native journal raw/display UTF8 bytes changed')
            require(int(query(instance,'SELECT COUNT(*) FROM sdp_hist.revisions'))==int(before)+1,'accepted source did not publish exactly one revision')
            print(f'PASS actual binary-prepared UTF8 {characters*2} bytes (near-budget journal for second case), raw/display hashes and atomic revision; elapsed={time.monotonic()-started:.2f}s',flush=True)
        before=query(instance,'SELECT COUNT(*) FROM sdp_hist.revisions')
        cursor=connection.cursor(prepared=True)
        try:
            cursor.execute('INSERT INTO hist_large_fixture.items VALUES(?,?)',(3,'ü'*1450000))
        except mysql.connector.Error as failure:
            require(failure.errno==62005 and '620005' in str(failure),'overflow did not report the declared capture limit')
        else:
            raise RuntimeError('UTF8 journal overflow was accepted')
        finally:
            cursor.close()
        require(query(instance,'SELECT COUNT(*) FROM hist_large_fixture.items WHERE id=3')=='0','overflow retained source data')
        require(query(instance,'SELECT COUNT(*) FROM sdp_hist.revisions')==before,'overflow retained a history revision')
        print('PASS UTF8 over-budget source/history rollback at unchanged 8 MiB capture quota',flush=True)
    finally:
        connection.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mysqld',type=Path,default=BIN/'mysqld.exe')
    parser.add_argument('--mysql',type=Path,default=BIN/'mysql.exe')
    parser.add_argument('--basedir',type=Path,default=BASEDIR)
    args=parser.parse_args()
    fixture=Fixture(args.mysqld.resolve(strict=True),args.mysql.resolve(strict=True),args.basedir.resolve(strict=True),SHELL,None)
    with fixture.scratch('hist-large-native') as root:
        with fixture.disposable(root/'server',server_options=('--sdp-hist-sql=ON',
                                '--sdp-hist-schemas=hist_large_fixture')) as instance:
            exercise(instance)


if __name__=='__main__':main()
