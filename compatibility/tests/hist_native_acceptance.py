"""Test native HIST on a fresh TLS server; --routines-only is catalog-only."""
import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import sys
import time
from .fixture import BASEDIR, BIN, HOST, HIDDEN, MIGRATION, REPOSITORY, SHELL, Fixture, local_port, mysql_client, query, require, run, stop, wait_ready


def execute(instance, source, error=None):
    env, command, _ = instance
    result = run(command, env, 60, script=source.rstrip()+'\n')
    if error is None:
        require(result.returncode == 0, result.stdout + result.stderr)
    else:
        require(result.returncode != 0 and error in result.stderr, result.stdout + result.stderr)
    return result.stdout.strip()


def command(instance, name, first='', second='', limit=100, routines_only=False):
    if routines_only:
        source = f"CALL sdp_hist.command('{name}','{first}','{second}',{limit});"
    elif name == 'log':
        source = f'HIST LOG LIMIT {limit};'
    elif name == 'status':
        source = 'HIST STATUS;'
    elif name == 'show':
        source = f"HIST SHOW '{first}';"
    else:
        source = f"HIST DIFF '{first}' TO '{second}';"
    output=query(instance,source)
    try:
        return json.loads(output)
    except json.JSONDecodeError as error:
        # These dispatcher operations only read history. Compare transports on
        # malformed output, then retain the original failure; never retry a
        # mutation or turn the diagnostic into a successful fallback.
        try:
            sys.path.insert(1,str(MIGRATION/'wire-v1/dependencies'))
            import mysql.connector
            parameters={v[2:].split('=',1)[0]:v.split('=',1)[1] for v in instance[1] if v.startswith('--') and '=' in v}
            connection=mysql.connector.connect(host=parameters['host'],port=int(parameters['port']),
                user=parameters.get('user','root'),password='',ssl_ca=parameters['ssl-ca'],
                ssl_verify_cert=True,use_pure=True,autocommit=True,connection_timeout=5,read_timeout=5)
            try:
                cursor=connection.cursor();cursor.execute(source)
                independent=cursor.fetchone()[0]
                json.loads(independent)
                while cursor.nextset(): pass
                cursor.close()
            finally:
                connection.close()
            env,classic,_=instance
            unbuffered=run([*classic,'--unbuffered','--execute='+source],env,10)
            print('READONLY JSON DIAGNOSTIC '+json.dumps(dict(cli_bytes=len(output.encode()),
                connector_bytes=len(independent.encode()),connector_json_valid=True,
                unbuffered_rc=unbuffered.returncode,unbuffered_bytes=len(unbuffered.stdout.encode()),
                unbuffered_json_valid=_valid_json(unbuffered.stdout))),flush=True)
        except Exception as diagnostic:
            print('READONLY JSON DIAGNOSTIC unavailable: '+type(diagnostic).__name__,flush=True)
        raise RuntimeError(f'HIST JSON response differs for {source}: {output!r}') from error


def _valid_json(value):
    try:
        json.loads(value)
        return True
    except (ValueError,TypeError):
        return False


def prepared(instance, source, values):
    assignments=["@__hist_source=CONVERT(X'%s' USING utf8mb4)" % source.encode().hex()]
    for i,value in enumerate(values):
        assignments.append("@__hist_p%d=CONVERT(X'%s' USING utf8mb4)" % (i,str(value).encode().hex()))
    binding=','.join('@__hist_p%d' % i for i in range(len(values)))
    script='SET '+','.join(assignments)+';PREPARE __hist_native_probe FROM @__hist_source;EXECUTE __hist_native_probe USING '+binding+';DEALLOCATE PREPARE __hist_native_probe;'
    return json.loads(query(instance,script))


@contextmanager
def restart_existing(fixture, root, environment, *, crash=False, stopped=None):
    """Restart only this test's verified disposable data directory."""
    require(root.parent.parent==REPOSITORY/'out/compatibility-tests','restart escaped test workspace')
    pid_file=root/'mysqld.pid'
    if pid_file.exists():
        require(stopped is not None and stopped.get('exit_code') is not None and
                pid_file.read_text(encoding='ascii').strip()==str(stopped.get('pid')),
                'refusing to remove a PID file not owned by an exited test process')
        # A forced process kill cannot remove its PID file. Waited process
        # identity above proves this one disposable file is stale.
        pid_file.unlink()
    port=local_port()
    classic=mysql_client(fixture.mysql,[f'--host={HOST}',f'--port={port}','--user=root',
        '--ssl-mode=VERIFY_CA',f"--ssl-ca={root/'data/ca.pem'}"])
    args=[str(fixture.mysqld),'--no-defaults',f'--basedir={fixture.basedir}',f"--datadir={root/'data'}",
        '--console','--no-monitor',f'--bind-address={HOST}',f'--port={port}',f"--pid-file={root/'mysqld.pid'}",
        f'--tmpdir={root}','--skip-log-bin','--loose-mysqlx=OFF','--require-secure-transport=ON',
        '--sdp-hist-sql=ON','--sdp-hist-schemas=hist_fixture']
    with (root/'restart.log').open('ab') as output:
        process=subprocess.Popen(args,env=environment,stdin=subprocess.DEVNULL,stdout=output,stderr=subprocess.STDOUT,creationflags=HIDDEN)
        ready=False
        try:
            wait_ready(process,classic,root,environment)
            ready=True
            yield environment,classic,[]
        finally:
            if crash:
                if process.poll() is None: process.kill()
                process.wait(timeout=20)
            else:
                stop(process,classic,environment,ready)
            if stopped is not None:
                stopped.update(pid=process.pid,exit_code=process.returncode)


def crash_recovery(fixture, root, environment, prior_head, receipt=None):
    pending=None
    stopped={}
    try:
        with restart_existing(fixture,root,environment,crash=True,stopped=stopped) as instance:
            require(command(instance,'log')['revisions'][0]['revision']==prior_head,'graceful restart lost graph head')
            execute(instance,"INSERT INTO hist_fixture.orders VALUES(88,'durable before crash',88);")
            durable_head=command(instance,'log')['revisions'][0]['revision']
            env,mysql,_=instance
            pending=subprocess.Popen(mysql,env=env,stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                text=True,encoding='utf-8',creationflags=HIDDEN)
            pending.stdin.write("START TRANSACTION;INSERT INTO hist_fixture.orders VALUES(89,'uncommitted crash',89);SELECT GET_LOCK('hist_native_crash_ready',0);SELECT SLEEP(300);\n")
            pending.stdin.close()
            deadline=time.monotonic()+15
            while query(instance,"SELECT IS_USED_LOCK('hist_native_crash_ready')")=='NULL':
                require(time.monotonic()<deadline,'pending transaction did not reach crash marker')
                time.sleep(.1)
        pending.wait(timeout=20)
        with restart_existing(fixture,root,environment,stopped=stopped) as instance:
            require(query(instance,'SELECT COUNT(*) FROM hist_fixture.orders WHERE id=88')=='1','crash lost committed source row')
            require(query(instance,'SELECT COUNT(*) FROM hist_fixture.orders WHERE id=89')=='0','crash retained uncommitted source row')
            require(command(instance,'log')['revisions'][0]['revision']==durable_head,'crash separated journal/head from committed data')
            latest=command(instance,'show',durable_head)
            require(latest['changes'][0]['after']['id']['value']=='88','crash recovery journal image differs')
            require(query(instance,'SELECT COUNT(*) FROM sdp_hist.events')==query(instance,'SELECT COUNT(*) FROM sdp_hist.revisions'),'crash separated committed event from revision')
            require(int(query(instance,"SELECT acked_position FROM sdp_hist.consumers WHERE actor='root@localhost' AND consumer='acceptance'"))>0,'restart lost durable consumer ACK')
            require(query(instance,"SELECT COUNT(*) FROM sdp_hist.tags WHERE name='acceptance_tag'")=='1','restart lost immutable tag')
            if receipt:
                replay=json.loads(execute(instance,f"HIST APPLY '{receipt['plan_id']}';"))
                require(replay['replayed'] is True and replay['revision']==receipt['revision'],'crash recovery lost idempotent apply receipt')
        print('PASS native graceful restart and forced-process crash recover source data/revision/head together',flush=True)
    finally:
        if pending is not None and pending.poll() is None:
            pending.kill();pending.wait(timeout=10)


def catalog_plans(instance):
    """Real source SELECT/locks and persistent preview; no native apply claim."""
    execute(instance,'CREATE TABLE hist_fixture.plan_rows(id BIGINT PRIMARY KEY,label TEXT,n BIGINT,end_date DATE,amount DECIMAL(12,2)) ENGINE=InnoDB;')
    engine_id=query(instance,"SELECT TABLE_ID FROM information_schema.INNODB_TABLES WHERE NAME='hist_fixture/plan_rows'")
    def image(label,n):
        return {k:dict(type=t,charset='utf8mb4',hex=str(v).encode().hex(),value=str(v)) for k,t,v in [('id',8,1),('label',252,label),('n',8,n),('end_date',10,'2027-02-20'),('amount',246,'12.50')]}
    def record(sql,before,after):
        change=dict(schema='hist_fixture',table='plan_rows',object_id='456',engine_id=engine_id,
            definition=[['id','bigint',3,63],['label','text',0,255],['n','bigint',0,63],['end_date','date',0,63],['amount','decimal(12,2)',0,63]],key_columns=['id'],
            operation='insert' if before is None else 'update',before=before,after=after)
        payload=json.dumps([change],ensure_ascii=True).encode().hex()
        execute(instance,f"START TRANSACTION;{sql};CALL sdp_hist.publish('root@localhost',CONVERT(0x{payload} USING utf8mb4));COMMIT;")
        return command(instance,'log',routines_only=True)['revisions'][0]['revision']
    a,b,c=image('A',10),image('B',10),image('B',20)
    record("INSERT INTO hist_fixture.plan_rows VALUES(1,'A',10,'2027-02-20',12.50)",None,a)
    target=record("UPDATE hist_fixture.plan_rows SET label='B' WHERE id=1",a,b)
    record('UPDATE hist_fixture.plan_rows SET n=20 WHERE id=1',b,c)
    plan=json.loads(execute(instance,f"CALL sdp_hist.preview('revert','{target}',NULL);"))
    require(len(plan['changes'])==1 and plan['conflicts']==[],'catalog preview lost net change')
    desired=plan['changes'][0]['desired']
    require(desired['label']['value']=='A' and desired['n']['value']=='20','revert preview overwrote independent later column')
    rendered=execute(instance,'START TRANSACTION;'+plan['changes'][0]['sql']+';SELECT label,n,end_date,amount FROM hist_fixture.plan_rows WHERE id=1;ROLLBACK;')
    require(rendered=='A\t20\t2027-02-20\t12.50','generated plan SQL lost DATE/DECIMAL image precision')
    require(query(instance,f"SELECT COUNT(*) FROM sdp_hist.plans WHERE plan_id='{plan['plan_id']}'")=='1','preview did not persist immutable plan')
    execute(instance,f"CALL sdp_hist.apply_plan('{plan['plan_id']}','');",'620031')
    require(query(instance,'SELECT label,n FROM hist_fixture.plan_rows WHERE id=1')=='B\t20','missing native kernel apply changed source')
    env,mysql,_=instance
    result=run([*mysql,'--force'],env,30,script=f"SET @hist_fixture_transaction=1;START TRANSACTION;INSERT INTO hist_fixture.plan_rows(id,label,n) VALUES(2,'pending',2);CALL sdp_hist.preview('revert','{target}',NULL);SELECT COUNT(*) FROM hist_fixture.plan_rows WHERE id=2;ROLLBACK;\n")
    require('620020' in result.stderr and result.stdout.strip()=='1',f'open transaction rejection differs: stdout={result.stdout!r} stderr={result.stderr!r}')
    print('PASS catalog-only immutable preview preserves later independent field; native apply gate and open-tx refusal preserve data',flush=True)


def native_plans(instance):
    execute(instance,'CREATE TABLE hist_fixture.plan_rows(id BIGINT PRIMARY KEY,label TEXT,n BIGINT) ENGINE=InnoDB;')
    execute(instance,"INSERT INTO hist_fixture.plan_rows VALUES(1,'A',10);")
    original=command(instance,'show','last')
    row_id=original['changes'][0]['row_id']
    execute(instance,"UPDATE hist_fixture.plan_rows SET label='B' WHERE id=1;")
    target=command(instance,'log')['revisions'][0]['revision']
    execute(instance,'UPDATE hist_fixture.plan_rows SET n=20 WHERE id=1;')
    execute(instance,f"DELIMITER $$\nCREATE FUNCTION hist_fixture.hist_dirty_id() RETURNS VARCHAR(32) MODIFIES SQL DATA BEGIN INSERT INTO hist_fixture.orders VALUES(91,'must not commit expression side effect',91);RETURN '{target}';END$$\nDELIMITER ;")
    count_before=query(instance,'SELECT COUNT(*) FROM sdp_hist.revisions')
    execute(instance,'HIST REVERT hist_fixture.hist_dirty_id() PREVIEW;','620084')
    require(query(instance,'SELECT COUNT(*) FROM hist_fixture.orders WHERE id=91')=='0','HIST expression side effect was implicitly committed')
    require(query(instance,'SELECT COUNT(*) FROM sdp_hist.revisions')==count_before,'HIST rejected expression produced a revision')
    plan=prepared(instance,'HIST REVERT ? PREVIEW',[target])
    require(plan['conflicts']==[] and plan['changes'][0]['desired']['n']['value']=='20','native revert preview lost independent column')
    applied=prepared(instance,'HIST APPLY ? MESSAGE ?',[plan['plan_id'],"reviewed ' Türkçe revert"])
    require(query(instance,'SELECT label,n FROM hist_fixture.plan_rows WHERE id=1')=='A\t20','native revert applied wrong image')
    require(command(instance,'show',applied['revision'])['kind']=='revert','apply revision kind differs')
    before=query(instance,'SELECT COUNT(*) FROM sdp_hist.revisions')
    replay=json.loads(execute(instance,f"HIST APPLY '{plan['plan_id']}';"))
    require(replay['replayed'] is True and replay['revision']==applied['revision'],'plan retry created different revision')
    require(query(instance,'SELECT COUNT(*) FROM sdp_hist.revisions')==before,'plan retry created a revision')
    restore=json.loads(execute(instance,f"HIST RESTORE '{target}' ROW '{row_id}' PREVIEW;"))
    execute(instance,"UPDATE hist_fixture.orders SET n=n+1 WHERE id=3;")
    execute(instance,f"HIST APPLY '{restore['plan_id']}';",'620021')
    require(query(instance,'SELECT label,n FROM hist_fixture.plan_rows WHERE id=1')=='A\t20','stale plan changed source')
    restore=json.loads(execute(instance,f"HIST RESTORE '{target}' ROW '{row_id}' PREVIEW;"))
    restored=json.loads(execute(instance,f"HIST APPLY '{restore['plan_id']}';"))
    require(query(instance,'SELECT label,n FROM hist_fixture.plan_rows WHERE id=1')=='B\t10','restore did not apply target image')
    execute(instance,'DELETE FROM hist_fixture.plan_rows WHERE id=1;')
    restore=json.loads(execute(instance,f"HIST RESTORE '{target}' ROW '{row_id}' PREVIEW;"))
    json.loads(execute(instance,f"HIST APPLY '{restore['plan_id']}';"))
    require(command(instance,'show','last')['changes'][0]['row_id']==row_id,'restore of deleted row lost stable identity')
    execute(instance,"UPDATE hist_fixture.plan_rows SET label='D' WHERE id=1;")
    conflict_target=command(instance,'log')['revisions'][0]['revision']
    execute(instance,"UPDATE hist_fixture.plan_rows SET label='E' WHERE id=1;")
    conflict=json.loads(execute(instance,f"HIST REVERT '{conflict_target}' PREVIEW;"))
    require(conflict['conflicts'],'later same-field write was not a conflict')
    execute(instance,f"HIST APPLY '{conflict['plan_id']}';",'620024')
    execute(instance,"CREATE USER hist_manager@localhost IDENTIFIED BY '' REQUIRE SSL;GRANT ALL ON sdp_hist.* TO hist_manager@localhost;GRANT PROCESS ON *.* TO hist_manager@localhost;GRANT SELECT ON performance_schema.global_variables TO hist_manager@localhost;GRANT SELECT,UPDATE ON hist_fixture.plan_rows TO hist_manager@localhost;")
    env,mysql,cli=instance
    manager=(env,[arg.replace('--user=root','--user=hist_manager') for arg in mysql],cli)
    owned=json.loads(execute(manager,f"HIST RESTORE '{target}' ROW '{row_id}' PREVIEW;"))
    execute(instance,'REVOKE UPDATE ON hist_fixture.plan_rows FROM hist_manager@localhost;')
    before=query(instance,'SELECT COUNT(*) FROM sdp_hist.revisions')
    execute(manager,f"HIST APPLY '{owned['plan_id']}';",'denied')
    require(query(instance,'SELECT label,n FROM hist_fixture.plan_rows WHERE id=1')=='E\t10','revoked permission retained apply data')
    require(query(instance,'SELECT COUNT(*) FROM sdp_hist.revisions')==before,'revoked permission created a revision')
    execute(instance,f"HIST APPLY '{owned['plan_id']}';",'620023')
    execute(instance,'CREATE TABLE hist_fixture.plan_guard(id BIGINT PRIMARY KEY,a BIGINT,b BIGINT,CHECK(a+b<=10)) ENGINE=InnoDB;')
    execute(instance,'INSERT INTO hist_fixture.plan_guard VALUES(1,10,0);UPDATE hist_fixture.plan_guard SET a=5;')
    guard_target=command(instance,'log')['revisions'][0]['revision']
    execute(instance,'UPDATE hist_fixture.plan_guard SET b=5;')
    guard=json.loads(execute(instance,f"HIST REVERT '{guard_target}' PREVIEW;"))
    before=query(instance,'SELECT COUNT(*) FROM sdp_hist.revisions')
    execute(instance,f"HIST APPLY '{guard['plan_id']}';",'Check constraint')
    require(query(instance,'SELECT a,b FROM hist_fixture.plan_guard')=='5\t5','constraint rejection retained partial apply')
    require(query(instance,'SELECT COUNT(*) FROM sdp_hist.revisions')==before,'constraint rejection created history')
    require(query(instance,f"SELECT COUNT(*) FROM sdp_hist.receipts WHERE plan_id='{guard['plan_id']}'")=='0','constraint rejection retained receipt')
    env,mysql,_=instance
    refusal=run([*mysql,'--force'],env,30,script=f"START TRANSACTION;INSERT INTO hist_fixture.plan_rows VALUES(2,'pending',2);HIST REVERT '{target}' PREVIEW;SELECT COUNT(*) FROM hist_fixture.plan_rows WHERE id=2;ROLLBACK;\n")
    require('620020' in refusal.stderr and refusal.stdout.strip()=='1','native open-tx refusal changed caller data')
    print('PASS native revert/restore, independent fields, stale plan, constraints, deleted-row identity and durable idempotent receipts',flush=True)
    return applied


def events_and_tags(instance):
    require(query(instance,'SELECT COUNT(*) FROM sdp_hist.events')==query(instance,'SELECT COUNT(*) FROM sdp_hist.revisions'),
            'commit-event count differs from durable revisions')
    first=json.loads(execute(instance,"CALL sdp_hist.poll_events('acceptance',2);"))
    duplicate=json.loads(execute(instance,"CALL sdp_hist.poll_events('acceptance',2);"))
    require(first['events'] and first['events']==duplicate['events'],'unacknowledged event delivery was lost or changed')
    require(all('before' not in event and 'after' not in event for event in first['events']),'event leaked row images')
    position=first['events'][0]['position']
    json.loads(execute(instance,f"CALL sdp_hist.ack_events('acceptance',{position});"))
    continued=json.loads(execute(instance,"CALL sdp_hist.poll_events('acceptance',2);"))
    require(all(e['position']>position for e in continued['events']),'ACK did not advance durable event cursor')
    execute(instance,"CALL sdp_hist.ack_events('acceptance',18446744073709551615);",'620042')
    revision=first['events'][0]['revision']
    tag=json.loads(execute(instance,f"CALL sdp_hist.create_tag('acceptance_tag','{revision}');"))
    require(tag['revision']==revision,'tag points at wrong immutable revision')
    execute(instance,f"CALL sdp_hist.create_tag('acceptance_tag','{revision}');")
    other=query(instance,f"SELECT revision FROM sdp_hist.revisions WHERE revision<>'{revision}' LIMIT 1")
    execute(instance,f"CALL sdp_hist.create_tag('acceptance_tag','{other}');",'620044')
    print('PASS durable commit events, duplicate delivery/ACK cursor and immutable revision tags',flush=True)


def library_data_scenario(instance):
    execute(instance,"""CREATE TABLE hist_fixture.copies(id BIGINT PRIMARY KEY,state VARCHAR(20)) ENGINE=InnoDB;
      CREATE TABLE hist_fixture.loans(id BIGINT PRIMARY KEY,member_id BIGINT,copy_id BIGINT,start_date DATE,end_date DATE) ENGINE=InnoDB;
      INSERT INTO hist_fixture.copies VALUES(781,'available'),(782,'available');
      START TRANSACTION;
      INSERT INTO hist_fixture.loans VALUES(9001,42,781,'2026-11-20','2026-12-20');
      UPDATE hist_fixture.copies SET state='loaned' WHERE id=781;COMMIT;
      START TRANSACTION;
      INSERT INTO hist_fixture.loans VALUES(9002,42,781,'2026-11-20','2026-12-20');
      UPDATE hist_fixture.copies SET state='loaned' WHERE id=781;COMMIT;
    """)
    duplicate=command(instance,'log')['revisions'][0]['revision']
    execute(instance,"START TRANSACTION;INSERT INTO hist_fixture.loans VALUES(9003,43,782,'2026-11-21','2026-12-21');UPDATE hist_fixture.copies SET state='loaned' WHERE id=782;COMMIT;")
    plan=json.loads(execute(instance,f"HIST REVERT '{duplicate}' PREVIEW;"))
    require(plan['conflicts']==[],'independent later loan blocked duplicate correction')
    execute(instance,f"HIST APPLY '{plan['plan_id']}';")
    require(query(instance,'SELECT GROUP_CONCAT(id ORDER BY id) FROM hist_fixture.loans')=='9001,9003','duplicate correction changed valid loans')
    require(query(instance,'SELECT state FROM hist_fixture.copies WHERE id=781')=='loaned','duplicate correction made still-loaned copy available')
    execute(instance,"UPDATE hist_fixture.loans SET end_date='2027-01-20' WHERE id=9001;UPDATE hist_fixture.loans SET end_date='2027-02-20' WHERE id=9001;")
    wrong_extension=command(instance,'log')['revisions'][0]['revision']
    plan=json.loads(execute(instance,f"HIST REVERT '{wrong_extension}' PREVIEW;"))
    execute(instance,f"HIST APPLY '{plan['plan_id']}';")
    require(query(instance,'SELECT end_date FROM hist_fixture.loans WHERE id=9001')=='2027-01-20','wrong extension did not revert to January')
    execute(instance,"UPDATE hist_fixture.loans SET end_date='2027-03-20' WHERE id=9001;")
    conflict=json.loads(execute(instance,f"HIST REVERT '{wrong_extension}' PREVIEW;"))
    require(conflict['conflicts'],'later valid extension did not conflict')
    execute(instance,f"HIST APPLY '{conflict['plan_id']}';",'620024')
    print('PASS native library data correction and DATE extension conflict; JOB compensation/legacy constraint migration are outside this case',flush=True)


def exercise(instance, routines_only):
    execute(instance, (REPOSITORY / 'compatibility/history/hist_catalog.sql').read_text(encoding='utf-8'))
    if routines_only:
        execute(instance,"""CREATE FUNCTION sdp_hist.STARDATAPARADISE_ACTOR() RETURNS VARCHAR(576) NO SQL SQL SECURITY INVOKER RETURN CURRENT_USER();
        CREATE FUNCTION sdp_hist.STARDATAPARADISE_TRANSACTION_ACTIVE() RETURNS BOOLEAN NO SQL SQL SECURITY INVOKER RETURN COALESCE(@hist_fixture_transaction,0);
        CREATE FUNCTION sdp_hist.STARDATAPARADISE_TRANSACTION_DIRTY() RETURNS BOOLEAN NO SQL SQL SECURITY INVOKER RETURN COALESCE(@hist_fixture_dirty,0);""")
    execute(instance, (REPOSITORY / 'compatibility/history/hist_plans.sql').read_text(encoding='utf-8'))
    execute(instance, (REPOSITORY / 'compatibility/history/hist_events.sql').read_text(encoding='utf-8'))
    execute(instance, "CREATE SCHEMA hist_fixture;CREATE TABLE hist_fixture.orders(id BIGINT PRIMARY KEY,label TEXT,n BIGINT) ENGINE=InnoDB;")
    if routines_only:
        def value(text, kind=252):
            return dict(type=kind, charset='utf8mb4', hex=str(text).encode().hex(), value=str(text))
        changes = [dict(schema='hist_fixture', table='orders', object_id='123', definition=[['id','bigint']],
                        key_columns=['id'], operation='insert', before=None,
                        after=dict(id=value(1,8),label=value('Türkçe'),n=value(2,8)))]
        payload = json.dumps(changes,ensure_ascii=True).encode().hex()
        publish = f"CALL sdp_hist.publish('root@localhost',CONVERT(0x{payload} USING utf8mb4));"
        execute(instance, 'START TRANSACTION;'+publish+'ROLLBACK;')
        require(query(instance,'SELECT COUNT(*) FROM sdp_hist.revisions')=='0','catalog rollback retained revision')
        execute(instance, 'START TRANSACTION;'+publish+'COMMIT;')
        log=command(instance,'log',routines_only=True)
        require(len(log['revisions'])==1,'catalog did not persist one revision')
        doc=command(instance,'show',log['revisions'][0]['revision'],routines_only=True)
        require(doc['changes'][0]['after']['label']['value']=='Türkçe','typed image changed')
        diff=command(instance,'diff','0','last',routines_only=True)
        change = diff['changes'][0]
        require(change['after']['id']['value']=='1','endpoint diff differs')
        require((change['schema'], change['table'], change['object_id']) == ('hist_fixture', 'orders', '123'),
                'endpoint diff does not identify the source table')
        first=log['revisions'][0]['revision']
        stable=doc['changes'][0]['row_id']
        original=changes[0]['after']
        updated={**original,'id':value(2,8),'n':value(9,8)}
        def catalog_change(before,after,operation):
            change={**changes[0],'before':before,'after':after,'operation':operation}
            payload=json.dumps([change],ensure_ascii=True).encode().hex()
            execute(instance,f"START TRANSACTION;CALL sdp_hist.publish('root@localhost',CONVERT(0x{payload} USING utf8mb4));COMMIT;")
        catalog_change(original,updated,'update')
        require(command(instance,'show','last',routines_only=True)['changes'][0]['row_id']==stable,'catalog PK update lost identity')
        catalog_change(updated,None,'delete')
        catalog_change(None,updated,'insert')
        require(command(instance,'show','last',routines_only=True)['changes'][0]['row_id']!=stable,'catalog PK reuse lost tombstone identity')
        require(command(instance,'diff',first,first,routines_only=True)['changes']==[],'endpoint DIFF retained unchanged rows')
        revisions=command(instance,'log',routines_only=True)['revisions']
        require(all(revisions[i]['parents']==[revisions[i+1]['revision']] for i in range(len(revisions)-1)),'durable parent chain differs')
        print('PASS catalog-only publication/rollback/typed images/PK identity/reuse/parent chain/LOG/SHOW/net DIFF (no native capture claim)',flush=True)
        catalog_plans(instance)
        events_and_tags(instance)
        return
    execute(instance,"START TRANSACTION;INSERT INTO hist_fixture.orders VALUES(1,'ilk',10);UPDATE hist_fixture.orders SET label='Türkçe' WHERE id=1;COMMIT;")
    log=command(instance,'log')
    require(len(log['revisions'])==1 and log['revisions'][0]['change_count']==2,'multiple statements did not form one revision')
    first=log['revisions'][0]['revision']
    require(prepared(instance,'HIST SHOW ?',[first])['revision']==first,'native HIST SHOW parameter marker differs')
    require(len(prepared(instance,'HIST LOG LIMIT ?',[1])['revisions'])==1,'native HIST LIMIT parameter marker differs')
    execute(instance,"DELIMITER $$\nCREATE PROCEDURE hist_fixture.hist_show_local(IN revision_id CHAR(32)) BEGIN HIST SHOW revision_id;END$$\nDELIMITER ;")
    require(json.loads(execute(instance,f"CALL hist_fixture.hist_show_local('{first}');"))['revision']==first,
            'native HIST readonly argument guard rejected a stored procedure local parameter')
    execute(instance,"HIST SHOW CONCAT(REPEAT('0',32),'extra');",'620015')
    for name in ('hist','diff','revert','preview','apply'):
        execute(instance,f'CREATE FUNCTION hist_fixture.{name}() RETURNS BIGINT NO SQL RETURN 17;')
        require(query(instance,f'USE hist_fixture;SELECT {name}();')=='17','HIST keyword broke generic function '+name)
    show=command(instance,'show',first)
    require(show['changes'][0]['row_id']==show['changes'][1]['row_id'],'row identity changed within transaction')
    require(show['changes'][1]['after']['label']['value']=='Türkçe','native text image differs')
    execute(instance,"START TRANSACTION;UPDATE hist_fixture.orders SET n=11;SAVEPOINT MixedCase;UPDATE hist_fixture.orders SET n=12;ROLLBACK TO mixedcase;COMMIT;")
    log=command(instance,'log')
    require(len(log['revisions'])==2 and log['revisions'][0]['change_count']==1,'savepoint did not trim write set')
    require(log['revisions'][0]['parents']==[first],'graph parent not durable predecessor')
    execute(instance,"START TRANSACTION;INSERT INTO hist_fixture.orders VALUES(2,'rollback',2);ROLLBACK;")
    require(len(command(instance,'log')['revisions'])==2,'rollback created a revision')
    execute(instance,"INSERT INTO hist_fixture.orders VALUES(3,'autocommit',3);")
    require(len(command(instance,'log')['revisions'])==3,'autocommit did not create revision')
    execute(instance,"START TRANSACTION;UPDATE hist_fixture.orders SET n=99 WHERE id=1;INSERT INTO hist_fixture.orders VALUES(3,'duplicate',0);",'Duplicate')
    require(query(instance,'SELECT n FROM hist_fixture.orders WHERE id=1')=='11','disconnect after failed statement retained uncommitted data')
    require(len(command(instance,'log')['revisions'])==3,'failed/disconnected transaction created a revision')
    env,mysql,_=instance
    failed_statement=run([*mysql,'--force'],env,30,script="START TRANSACTION;INSERT INTO hist_fixture.orders VALUES(20,'survives statement rollback',20);INSERT INTO hist_fixture.orders VALUES(21,'must rollback statement',21),(3,'duplicate',3);COMMIT;\n")
    require('Duplicate' in failed_statement.stderr,'multi-row failure fixture did not fail')
    require(query(instance,'SELECT COUNT(*) FROM hist_fixture.orders WHERE id=21')=='0','failed multirow statement retained source row')
    partial=command(instance,'show','last')
    require(len(partial['changes'])==1 and partial['changes'][0]['after']['id']['value']=='20',
            'failed statement retained journal changes or erased earlier transaction writes')
    stable_row=show['changes'][0]['row_id']
    execute(instance,'UPDATE hist_fixture.orders SET id=10 WHERE id=1;')
    require(command(instance,'show','last')['changes'][0]['row_id']==stable_row,'PK change replaced stable row identity')
    execute(instance,'DELETE FROM hist_fixture.orders WHERE id=10;')
    execute(instance,"INSERT INTO hist_fixture.orders VALUES(10,'reused',10);")
    require(command(instance,'show','last')['changes'][0]['row_id']!=stable_row,'reused PK inherited deleted row identity')
    execute(instance,"CREATE USER hist_writer@localhost IDENTIFIED BY '' REQUIRE SSL;GRANT SELECT,INSERT,UPDATE,DELETE ON hist_fixture.* TO hist_writer@localhost;")
    env,mysql,cli=instance
    writer=(env,[arg.replace('--user=root','--user=hist_writer') for arg in mysql],cli)
    execute(writer,"INSERT INTO hist_fixture.orders VALUES(7,'least privilege',7);")
    require(command(instance,'show','last')['actor']=='hist_writer@localhost','native capture lost authenticated source actor')
    execute(writer,'HIST LOG;','denied')
    execute(instance,"""DELIMITER $$
      CREATE DEFINER='root'@'localhost' PROCEDURE hist_fixture.definer_write() SQL SECURITY DEFINER
      BEGIN
        START TRANSACTION;
        INSERT INTO hist_fixture.orders VALUES(8,'definer source',8);
        UPDATE hist_fixture.orders SET n=9 WHERE id=8;
        COMMIT;
      END$$
      DELIMITER ;
      GRANT EXECUTE ON PROCEDURE hist_fixture.definer_write TO hist_writer@localhost;
    """)
    count_before=int(query(instance,'SELECT COUNT(*) FROM sdp_hist.revisions'))
    execute(writer,'CALL hist_fixture.definer_write();')
    definer_revision=command(instance,'show','last')
    require(int(query(instance,'SELECT COUNT(*) FROM sdp_hist.revisions'))==count_before+1,'definer procedure transaction lost atomic revision')
    require(definer_revision['actor']=='hist_writer@localhost','SQL SECURITY DEFINER replaced authenticated revision actor')
    require(len(definer_revision['changes'])==2 and all(c['effective_actor']=='root@localhost' for c in definer_revision['changes']),
            'definer source effective actor differs from execution security context')
    count_before=query(instance,'SELECT COUNT(*) FROM sdp_hist.revisions')
    execute(instance,'CREATE TABLE hist_fixture.guarded(id BIGINT PRIMARY KEY,n BIGINT CHECK(n>0)) ENGINE=InnoDB;')
    execute(instance,'INSERT INTO hist_fixture.guarded VALUES(1,-1);','Check constraint')
    require(query(instance,'SELECT COUNT(*) FROM sdp_hist.revisions')==count_before,'constraint rejection created a revision')
    execute(instance,'ALTER TABLE hist_fixture.orders ADD COLUMN forbidden INT;','620013')
    previous=query(instance,'SELECT n FROM hist_fixture.orders WHERE id=3')
    execute(instance,"INSERT INTO hist_fixture.orders VALUES(3,'ignored input',0) ON DUPLICATE KEY UPDATE label='upsert';")
    upsert=command(instance,'show','last')['changes'][0]
    require(upsert['before']['n']['value']==previous and upsert['after']['n']['value']==previous,'upsert write set lost an unmentioned column')
    execute(instance,'CREATE TABLE hist_fixture.big_images(id BIGINT PRIMARY KEY,payload LONGBLOB) ENGINE=InnoDB;')
    execute(instance,"INSERT INTO hist_fixture.big_images VALUES(1,X'0001feff');")
    require(command(instance,'show','last')['changes'][0]['after']['payload']['hex']=='0001feff','native BLOB image lost bytes')
    execute(instance,"UPDATE hist_fixture.big_images SET payload=X'00ff00' WHERE id=1;")
    blob_change=command(instance,'show','last')['changes'][0]
    require(blob_change['before']['payload']['hex']=='0001feff' and blob_change['after']['payload']['hex']=='00ff00',
            'native BLOB update aliased the before/after records')
    execute(instance,"CREATE TABLE hist_fixture.enum_rows(id BIGINT PRIMARY KEY,state ENUM('a','ä') CHARACTER SET latin1) ENGINE=InnoDB;INSERT INTO hist_fixture.enum_rows VALUES(1,'ä');")
    enum_change=command(instance,'show','last')['changes'][0]
    require(enum_change['after']['state']['hex']=='e4' and enum_change['after']['state']['value']=='ä',
            'native latin1 ENUM image lost bytes or UTF-8 display')
    require('ä' in enum_change['definition'][1][1],'native enum definition charset corrupted journal JSON')
    count_before=query(instance,'SELECT COUNT(*) FROM sdp_hist.revisions')
    execute(instance,"INSERT IGNORE INTO hist_fixture.big_images VALUES(2,REPEAT('x',5242880));",'620005')
    require(query(instance,'SELECT COUNT(*) FROM hist_fixture.big_images WHERE id=2')=='0','IGNORE bypassed capture overflow rollback')
    require(query(instance,'SELECT COUNT(*) FROM sdp_hist.revisions')==count_before,'capture overflow created a revision')
    execute(instance,'CREATE TABLE hist_fixture.timestamp_rows(id BIGINT PRIMARY KEY,observed_at TIMESTAMP(6) DEFAULT CURRENT_TIMESTAMP(6)) ENGINE=InnoDB;')
    execute(instance,'INSERT INTO hist_fixture.timestamp_rows(id) VALUES(1);','620049')
    require(query(instance,'SELECT COUNT(*) FROM hist_fixture.timestamp_rows')=='0','unsupported TIMESTAMP capture changed source')
    require(query(instance,'SELECT COUNT(*) FROM sdp_hist.revisions')==count_before,'unsupported TIMESTAMP capture produced a revision')
    receipt=native_plans(instance)
    library_data_scenario(instance)
    # A missing metadata table must fail closed and roll back source data.
    execute(instance,'RENAME TABLE sdp_hist.changes TO sdp_hist.changes_hidden;')
    execute(instance,"INSERT INTO hist_fixture.orders VALUES(4,'must rollback',4);",'620')
    require(query(instance,'SELECT COUNT(*) FROM hist_fixture.orders WHERE id=4')=='0','journal failure committed source row')
    execute(instance,'RENAME TABLE sdp_hist.changes_hidden TO sdp_hist.changes;')
    events_and_tags(instance)
    print('PASS native same-transaction capture, parent graph, rollback/savepoint/autocommit and journal failure atomicity',flush=True)
    return receipt


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mysqld',type=Path,default=BIN/'mysqld.exe')
    parser.add_argument('--mysql',type=Path,default=BIN/'mysql.exe')
    parser.add_argument('--basedir',type=Path,default=BASEDIR)
    parser.add_argument('--routines-only',action='store_true')
    args=parser.parse_args()
    fixture=Fixture(args.mysqld.resolve(strict=True),args.mysql.resolve(strict=True),args.basedir.resolve(strict=True),SHELL,None)
    with fixture.scratch('hist-native') as root:
        with fixture.disposable(root/'server',server_options=() if args.routines_only else
                                ('--sdp-hist-sql=ON','--sdp-hist-schemas=hist_fixture')) as instance:
            receipt=exercise(instance,args.routines_only)
            if not args.routines_only:
                environment=instance[0]
                head=command(instance,'log')['revisions'][0]['revision']
        if not args.routines_only:
            crash_recovery(fixture,root/'server',environment,head,receipt)
            with fixture.disposable(root/'binlog',server_options=('--sdp-hist-sql=ON',
                                    '--sdp-hist-schemas=hist_binlog_fixture','--log-bin=hist-native-binlog')) as logged:
                require(query(logged,'SELECT @@log_bin')=='1','binlog acceptance did not enable binary log')
                execute(logged,(REPOSITORY/'compatibility/history/hist_catalog.sql').read_text(encoding='utf-8'))
                execute(logged,'CREATE SCHEMA hist_binlog_fixture;CREATE TABLE hist_binlog_fixture.items(id BIGINT PRIMARY KEY) ENGINE=InnoDB;')
                execute(logged,'INSERT INTO hist_binlog_fixture.items VALUES(1);','620014')
                require(query(logged,'SELECT COUNT(*) FROM hist_binlog_fixture.items')=='0','unsupported binlog capture changed source')
                print('PASS binlog ON native HIST DML fails closed before source mutation',flush=True)


if __name__=='__main__':
    main()
