"""Exercise HIST publisher ACLs on an isolated real TLS/InnoDB server."""
import argparse
import json
from pathlib import Path

from .fixture import BASEDIR, BIN, SHELL, Fixture, REPOSITORY, query, require
from .hist_native_acceptance import execute


ACCOUNT="'__sdp_hist_internal'@'localhost'"
MARKER=" ATTRIBUTE '{\"sdp_hist_publisher\":\"v1\"}'"


def account_state(instance):
    """Record settings and grants without exposing password authentication data."""
    return (query(instance,"SELECT account_locked,plugin,SHA2(authentication_string,256),password_expired,CAST(User_attributes AS CHAR) FROM mysql.user WHERE User='__sdp_hist_internal' AND Host='localhost'"),
            tuple(sorted(query(instance,'SHOW GRANTS FOR '+ACCOUNT).splitlines())))


def app_grants_survive(instance,catalog):
    # One account exercises literal quoting under both SQL modes, including an
    # apostrophe and backslash. A role covers grants whose grantee cannot login.
    user="hist_quote'\\reader"
    account="'"+user.replace("'","''")+"'@'localhost'"
    no_backslash="SET SESSION sql_mode=CONCAT_WS(',',@@sql_mode,'NO_BACKSLASH_ESCAPES');"
    execute(instance,no_backslash+f"CREATE USER {account} IDENTIFIED BY '' REQUIRE SSL;CREATE ROLE hist_reader_role;"
        f"GRANT SELECT ON sdp_hist.revisions TO {account};"
        f"GRANT EXECUTE ON PROCEDURE sdp_hist.command TO {account};"
        f"GRANT EXECUTE ON FUNCTION sdp_hist.key_hash TO {account} WITH GRANT OPTION;"
        f"GRANT EXECUTE ON FUNCTION sdp_hist.value_sql TO {account};"
        "GRANT EXECUTE,ALTER ROUTINE ON PROCEDURE sdp_hist.create_tag TO hist_reader_role;")
    def snapshot():
        return (tuple(sorted(query(instance,no_backslash+'SHOW GRANTS FOR '+account).splitlines())),
                tuple(sorted(query(instance,'SHOW GRANTS FOR hist_reader_role').splitlines())))
    before=snapshot()
    plans=(REPOSITORY/'compatibility/history/hist_plans.sql').read_text(encoding='utf-8')
    events=(REPOSITORY/'compatibility/history/hist_events.sql').read_text(encoding='utf-8')
    for mode in ('','NO_BACKSLASH_ESCAPES'):
        prefix="SET SESSION sql_mode='"+mode+"';"
        execute(instance,prefix+catalog)
        execute(instance,prefix+plans)
        execute(instance,prefix+events)
        require(snapshot()==before,'catalog reinstall changed bounded account/role routine privileges')
    env,mysql,cli=instance
    reader=(env,[arg.replace('--user=root','--user='+user) for arg in mysql],cli)
    require(isinstance(json.loads(query(reader,"CALL sdp_hist.command('log','','',100);"))['revisions'],list),
            'reader EXECUTE grant was not callable after reinstall')
    require(len(query(reader,"SELECT sdp_hist.key_hash(JSON_OBJECT('id',JSON_OBJECT('hex','31')),JSON_ARRAY('id'));"))==64,
            'function EXECUTE/GRANT OPTION profile was not callable after reinstall')
    require(query(reader,"SELECT sdp_hist.value_sql(CAST('null' AS JSON));")=='NULL','plan helper EXECUTE was lost on reinstall')
    require(query(instance,"SELECT COUNT(*) FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA='mysql' AND ROUTINE_NAME LIKE '__sdp_hist_%_restore_grants_v1'")=='0',
            'installer left a protected grant-restoration helper behind')
    print('PASS bounded app/role Execute/Alter Routine/Grant Option and quoted account survive catalog/plans/events reinstall in both SQL modes',flush=True)


def exercise(instance):
    catalog=(REPOSITORY/'compatibility/history/hist_catalog.sql').read_text(encoding='utf-8')
    execute(instance,"CREATE DATABASE hist_acl_fixture;CREATE TABLE hist_acl_fixture.protected_rows(id BIGINT PRIMARY KEY) ENGINE=InnoDB;CREATE ROLE hist_acl_role;")
    cases=(
        ('unmanaged account', 'CREATE USER '+ACCOUNT, ''),
        ('unlocked managed marker', 'CREATE USER '+ACCOUNT+MARKER, ''),
        ('static global privilege', 'CREATE USER '+ACCOUNT+' ACCOUNT LOCK'+MARKER, 'GRANT SELECT ON *.* TO '+ACCOUNT),
        ('dynamic global privilege', 'CREATE USER '+ACCOUNT+' ACCOUNT LOCK'+MARKER, 'GRANT BACKUP_ADMIN ON *.* TO '+ACCOUNT),
        ('schema privilege', 'CREATE USER '+ACCOUNT+' ACCOUNT LOCK'+MARKER, 'GRANT SELECT ON hist_acl_fixture.* TO '+ACCOUNT),
        ('table privilege', 'CREATE USER '+ACCOUNT+' ACCOUNT LOCK'+MARKER, 'GRANT INSERT ON hist_acl_fixture.protected_rows TO '+ACCOUNT),
        ('column privilege', 'CREATE USER '+ACCOUNT+' ACCOUNT LOCK'+MARKER, 'GRANT SELECT(id) ON hist_acl_fixture.protected_rows TO '+ACCOUNT),
        ('assigned role', 'CREATE USER '+ACCOUNT+' ACCOUNT LOCK'+MARKER, 'GRANT hist_acl_role TO '+ACCOUNT),
    )
    for label,create,grant in cases:
        execute(instance,create+';'+(grant+';' if grant else ''))
        before=account_state(instance)
        execute(instance,catalog,'HIST_PRIVATE_PUBLISHER_ACCOUNT_COLLISION')
        require(account_state(instance)==before,label+' collision changed existing account settings/grants')
        execute(instance,'DROP USER '+ACCOUNT+';')
    execute(instance,catalog)
    valid=account_state(instance)
    require(valid[0].startswith('Y\t'),'private publisher account is not locked')
    require(all(' ON *.* ' not in grant.replace('GRANT USAGE ON *.*','GRANT USAGE') for grant in valid[1]),'publisher has global grants')
    execute(instance,catalog)
    require(account_state(instance)==valid,'idempotent catalog installation changed the account privilege profile')
    # A marker alone does not establish ownership: an extra privilege on an
    # otherwise installed account must fail before the catalog is rewritten.
    execute(instance,'GRANT DELETE ON hist_acl_fixture.protected_rows TO '+ACCOUNT+';')
    before=account_state(instance)
    execute(instance,catalog,'HIST_PRIVATE_PUBLISHER_ACCOUNT_COLLISION')
    require(account_state(instance)==before,'marked account collision removed an unexpected privilege')
    # Explicit test cleanup, not installer behavior, restores this disposable
    # fixture's expected account profile.
    execute(instance,'REVOKE DELETE ON hist_acl_fixture.protected_rows FROM '+ACCOUNT+';')
    execute(instance,catalog)
    print('PASS HIST account collision preserves settings/grants for eight privilege/role cases and managed-account drift',flush=True)

    # All product routines retain a bounded definer, even when an administrator
    # switches an INVOKER routine to DEFINER after installation.
    execute(instance,(REPOSITORY/'compatibility/history/hist_plans.sql').read_text(encoding='utf-8'))
    execute(instance,(REPOSITORY/'compatibility/history/hist_events.sql').read_text(encoding='utf-8'))
    require(query(instance,"SELECT COUNT(*) FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA='sdp_hist' AND (DEFINER<>'__sdp_hist_internal@localhost' OR SECURITY_TYPE<>'INVOKER')")=='0',
            'a product routine retained installer privileges')
    execute(instance,"CREATE USER hist_acl_manager@localhost IDENTIFIED BY '' REQUIRE SSL;GRANT ALL ON `sdp\\_hist`.* TO hist_acl_manager@localhost;")
    execute(instance,"CREATE DEFINER='__sdp_hist_internal'@'localhost' PROCEDURE sdp_hist.acl_probe() SQL SECURITY INVOKER INSERT INTO hist_acl_fixture.protected_rows VALUES(1);")
    execute(instance,'GRANT EXECUTE ON PROCEDURE sdp_hist.acl_probe TO '+ACCOUNT+';')
    env,mysql,cli=instance
    manager=(env,[arg.replace('--user=root','--user=hist_acl_manager') for arg in mysql],cli)
    execute(manager,'ALTER PROCEDURE sdp_hist.acl_probe SQL SECURITY DEFINER;')
    execute(manager,'CALL sdp_hist.acl_probe();','denied')
    require(query(instance,'SELECT COUNT(*) FROM hist_acl_fixture.protected_rows')=='0','ALTER SQL SECURITY escalated to installer privileges')
    execute(instance,'DROP PROCEDURE sdp_hist.acl_probe;')

    # Execute the real invoker publisher under the exact normal ACL principal.
    # This tests its object grants; it does not claim native handler capture.
    execute(instance,"""DELIMITER $$
      CREATE DEFINER='__sdp_hist_internal'@'localhost' PROCEDURE sdp_hist.acl_publish_probe()
      SQL SECURITY DEFINER BEGIN
        CALL sdp_hist.publish('acl_probe@localhost',JSON_ARRAY(JSON_OBJECT(
          'schema','hist_acl_fixture','table','protected_rows','object_id','987',
          'definition',JSON_ARRAY(JSON_ARRAY('id','bigint')),'key_columns',JSON_ARRAY('id'),
          'operation','insert','before',NULL,'after',JSON_OBJECT('id',JSON_OBJECT('type',8,'charset','binary','hex','31','value','1')))));
      END$$
      DELIMITER ;
      """)
    execute(instance,'GRANT EXECUTE ON PROCEDURE sdp_hist.acl_publish_probe TO '+ACCOUNT+';')
    before=query(instance,'SELECT COUNT(*) FROM sdp_hist.revisions')
    execute(instance,'START TRANSACTION;CALL sdp_hist.acl_publish_probe();ROLLBACK;')
    require(query(instance,'SELECT COUNT(*) FROM sdp_hist.revisions')==before,'private publication escaped outer rollback')
    execute(instance,'DROP PROCEDURE sdp_hist.acl_publish_probe;')
    execute(instance,catalog)
    print('PASS real limited-principal publication joins rollback; namespace ALTER DEFINER cannot gain application DML',flush=True)
    app_grants_survive(instance,catalog)
    execute(instance,"""INSERT INTO sdp_hist.revisions(revision,parent,lineage,server_identity,branch,actor,summary,change_count)
      SELECT REPEAT('1',32),NULL,lineage,server_identity,'main','migration_fixture','preserve old transaction',0 FROM sdp_hist.identity;
      ALTER TABLE sdp_hist.revisions DROP COLUMN parent2;
    """)
    before=query(instance,"SELECT sequence,revision,IFNULL(parent,''),lineage,server_identity,branch,actor,summary,change_count FROM sdp_hist.revisions")
    execute(instance,catalog)
    require(query(instance,"SELECT sequence,revision,IFNULL(parent,''),lineage,server_identity,branch,actor,summary,change_count FROM sdp_hist.revisions")==before,
            'parent2 migration rewrote an existing transaction')
    require(query(instance,'SELECT parent2 IS NULL FROM sdp_hist.revisions')=='1','parent2 migration invented merge ancestry')
    execute(instance,catalog)
    require(query(instance,'SELECT COUNT(*) FROM sdp_hist.revisions')=='1','parent2 migration duplicated an existing transaction')
    print('PASS additive parent2 migration and idempotent reinstall preserve existing single-parent transactions',flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mysqld',type=Path,default=BIN/'mysqld.exe')
    parser.add_argument('--mysql',type=Path,default=BIN/'mysql.exe')
    parser.add_argument('--basedir',type=Path,default=BASEDIR)
    args=parser.parse_args()
    fixture=Fixture(args.mysqld.resolve(strict=True),args.mysql.resolve(strict=True),args.basedir.resolve(strict=True),SHELL,None)
    with fixture.scratch('hist-catalog-acl') as root:
        with fixture.disposable(root/'server') as instance:
            exercise(instance)


if __name__=='__main__':
    main()
