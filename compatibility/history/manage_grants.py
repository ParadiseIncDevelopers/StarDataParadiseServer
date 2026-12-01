"""Regenerate fixed managed-routine grant preservation in the three SQL installers."""
from pathlib import Path
import re
ROOT=Path(__file__).resolve().parent
BEGIN='-- BEGIN HIST MANAGED GRANT SNAPSHOT\n'
END='-- END HIST MANAGED GRANT SNAPSHOT\n'
RESTORE_BEGIN='-- BEGIN HIST MANAGED GRANT RESTORE\n'
RESTORE_END='-- END HIST MANAGED GRANT RESTORE\n'

def quoted(value): return "'"+value.replace("'","''")+"'"
def generated(text,kind):
    for left,right in ((BEGIN,END),(RESTORE_BEGIN,RESTORE_END)):
        text=re.sub(re.escape(left)+r'.*?'+re.escape(right),'',text,flags=re.S)
    routines=re.findall(r"CREATE DEFINER='__sdp_hist_internal'@'localhost' (FUNCTION|PROCEDURE) sdp_hist\.([a-z_]+)\(",text)
    assert routines
    allowed=' OR '.join("(Routine_type="+quoted(t)+" AND Routine_name="+quoted(n)+")" for t,n in routines)
    typed=' OR '.join("(type_value="+quoted(t)+" AND routine_value="+quoted(n)+")" for t,n in routines)
    helper='__sdp_hist_'+kind+'_restore_grants_v1'
    table='__saved_'+kind+'_routine_grants_v1'
    fingerprint="SHA2(CAST(JSON_OBJECT('plugin',u.plugin,'authentication_string',u.authentication_string,'locked',u.account_locked,'attributes',u.User_attributes) AS CHAR),256)"
    prefix=f'''{BEGIN}-- Run on a dedicated administrator connection and stop on the first error.
-- A component namespace author cannot replace this mysql-schema helper.
SET @__hist_grants_helper_ok=NOT EXISTS(SELECT 1 FROM information_schema.ROUTINES
  WHERE ROUTINE_SCHEMA='mysql' AND ROUTINE_NAME='{helper}'
    AND (ROUTINE_TYPE<>'PROCEDURE' OR DEFINER<>'__sdp_hist_internal@localhost' OR SECURITY_TYPE<>'INVOKER'));
SET @__hist_grants_assert=IF(@__hist_grants_helper_ok,'DO 0',
  'SELECT * FROM information_schema.HIST_ROUTINE_RESTORE_HELPER_COLLISION');
PREPARE __hist_grants_check FROM @__hist_grants_assert;
EXECUTE __hist_grants_check;
DEALLOCATE PREPARE __hist_grants_check;
CREATE TEMPORARY TABLE sdp_hist.{table} AS
  SELECT p.User,p.Host,p.Routine_name,p.Routine_type,CAST(p.Proc_priv AS CHAR(128)) privileges,
    {fingerprint} account_fingerprint
  FROM mysql.procs_priv p JOIN mysql.user u ON BINARY u.User=BINARY p.User AND BINARY u.Host=BINARY p.Host
  WHERE p.Db='sdp_hist' AND ({allowed})
    AND NOT(BINARY p.User=BINARY '__sdp_hist_internal' AND BINARY p.Host=BINARY 'localhost');
DELIMITER $$
DROP PROCEDURE IF EXISTS mysql.{helper}$$
CREATE DEFINER='__sdp_hist_internal'@'localhost' PROCEDURE mysql.{helper}()
SQL SECURITY INVOKER
BEGIN
  DECLARE user_value VARCHAR(128); DECLARE host_value VARCHAR(1024); DECLARE routine_value VARCHAR(64);
  DECLARE type_value VARCHAR(16); DECLARE privileges_value VARCHAR(128); DECLARE grant_value VARCHAR(128);
  DECLARE account_hash CHAR(64); DECLARE done BOOLEAN DEFAULT FALSE;
  DECLARE saved_grants CURSOR FOR SELECT User,Host,Routine_name,Routine_type,privileges,account_fingerprint FROM sdp_hist.{table};
  DECLARE CONTINUE HANDLER FOR NOT FOUND SET done=TRUE;
  OPEN saved_grants;
  grant_loop: LOOP
    FETCH saved_grants INTO user_value,host_value,routine_value,type_value,privileges_value,account_hash;
    IF done THEN LEAVE grant_loop; END IF;
    IF NOT({typed}) OR NOT(account_hash<=>(SELECT {fingerprint} FROM mysql.user u
      WHERE BINARY u.User=BINARY user_value AND BINARY u.Host=BINARY host_value)) THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='HIST saved routine grant account or fixed scope changed';
    END IF;
    SET grant_value=CONCAT_WS(',',IF(FIND_IN_SET('Execute',privileges_value),'EXECUTE',NULL),
      IF(FIND_IN_SET('Alter Routine',privileges_value),'ALTER ROUTINE',NULL),
      IF(FIND_IN_SET('Grant',privileges_value),'GRANT OPTION',NULL));
    IF grant_value='' THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='HIST saved routine privilege set is invalid'; END IF;
    IF FIND_IN_SET('NO_BACKSLASH_ESCAPES',@@sql_mode)=0 THEN
      SET user_value=REPLACE(user_value,CHAR(92),CONCAT(CHAR(92),CHAR(92))),host_value=REPLACE(host_value,CHAR(92),CONCAT(CHAR(92),CHAR(92)));
    END IF;
    SET @__hist_restore_grant=CONCAT('GRANT ',grant_value,' ON ',type_value,' `sdp_hist`.`',REPLACE(routine_value,'`','``'),'` TO ',
      CHAR(39),REPLACE(user_value,CHAR(39),CONCAT(CHAR(39),CHAR(39))),CHAR(39),'@',
      CHAR(39),REPLACE(host_value,CHAR(39),CONCAT(CHAR(39),CHAR(39))),CHAR(39));
    PREPARE __hist_restore_grant_stmt FROM @__hist_restore_grant;
    EXECUTE __hist_restore_grant_stmt;
    DEALLOCATE PREPARE __hist_restore_grant_stmt;
  END LOOP;
  CLOSE saved_grants;
END$$
DELIMITER ;
SET @__hist_grants_helper_ok=NULL,@__hist_grants_assert=NULL;
{END}'''
    restore=f'''\n{RESTORE_BEGIN}CALL mysql.{helper}();
DROP PROCEDURE mysql.{helper};
DROP TEMPORARY TABLE sdp_hist.{table};
SET @__hist_restore_grant=NULL;
{RESTORE_END}'''
    assert 'DELIMITER $$' in text
    return text.replace('DELIMITER $$',prefix+'\nDELIMITER $$',1).rstrip()+'\n'+restore

def main():
    for kind in ('catalog','plans','events'):
        path=ROOT/('hist_'+kind+'.sql')
        path.write_text(generated(path.read_text(encoding='utf-8'),kind),encoding='utf-8')
if __name__=='__main__': main()
