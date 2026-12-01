-- HIST native DML journal, catalog version 1. Install as the server administrator.
-- Source capture comes from handler.cc; this catalog creates no source triggers.
CREATE DATABASE IF NOT EXISTS sdp_hist;
-- Private bounded definer. Existing accounts/grants are never locked, revoked
-- or reassigned. Stop installation on the explicit collision assertion.
CREATE USER IF NOT EXISTS '__sdp_hist_internal'@'localhost' ACCOUNT LOCK
  ATTRIBUTE '{"sdp_hist_publisher":"v1"}';
SET @__hist_private_grantee=CONCAT(CHAR(39),'__sdp_hist_internal',CHAR(39),'@',CHAR(39),'localhost',CHAR(39));
SET @__hist_private_owner=(SELECT COUNT(*)=1 FROM mysql.user
  WHERE User='__sdp_hist_internal' AND Host='localhost' AND account_locked='Y'
    AND JSON_UNQUOTE(JSON_EXTRACT(User_attributes,'$.metadata.sdp_hist_publisher'))='v1');
SET @__hist_private_owner=@__hist_private_owner AND NOT EXISTS(
  SELECT 1 FROM information_schema.USER_PRIVILEGES WHERE GRANTEE=@__hist_private_grantee
    AND (PRIVILEGE_TYPE<>'USAGE' OR IS_GRANTABLE<>'NO'));
SET @__hist_private_owner=@__hist_private_owner AND NOT EXISTS(
  SELECT 1 FROM mysql.global_grants WHERE USER='__sdp_hist_internal' AND HOST='localhost');
SET @__hist_private_owner=@__hist_private_owner AND NOT EXISTS(
  SELECT 1 FROM information_schema.SCHEMA_PRIVILEGES WHERE GRANTEE=@__hist_private_grantee);
SET @__hist_private_owner=@__hist_private_owner AND NOT EXISTS(
  SELECT 1 FROM information_schema.COLUMN_PRIVILEGES WHERE GRANTEE=@__hist_private_grantee);
SET @__hist_private_owner=@__hist_private_owner AND NOT EXISTS(
  SELECT 1 FROM information_schema.TABLE_PRIVILEGES WHERE GRANTEE=@__hist_private_grantee
    AND (IS_GRANTABLE<>'NO' OR NOT (
      (TABLE_SCHEMA='sdp_hist' AND TABLE_NAME='identity' AND PRIVILEGE_TYPE IN ('SELECT'))
      OR (TABLE_SCHEMA='sdp_hist' AND TABLE_NAME='branches' AND PRIVILEGE_TYPE IN ('SELECT','UPDATE'))
      OR (TABLE_SCHEMA='sdp_hist' AND TABLE_NAME='revisions' AND PRIVILEGE_TYPE IN ('SELECT','INSERT'))
      OR (TABLE_SCHEMA='sdp_hist' AND TABLE_NAME='changes' AND PRIVILEGE_TYPE IN ('SELECT','INSERT'))
      OR (TABLE_SCHEMA='sdp_hist' AND TABLE_NAME='live_rows' AND PRIVILEGE_TYPE IN ('SELECT','INSERT','DELETE'))
      OR (TABLE_SCHEMA='sdp_hist' AND TABLE_NAME='plans' AND PRIVILEGE_TYPE IN ('SELECT'))
      OR (TABLE_SCHEMA='sdp_hist' AND TABLE_NAME='receipts' AND PRIVILEGE_TYPE IN ('SELECT','UPDATE'))
      OR (TABLE_SCHEMA='sdp_hist' AND TABLE_NAME='events' AND PRIVILEGE_TYPE IN ('INSERT'))
    )));
SET @__hist_private_owner=@__hist_private_owner AND NOT EXISTS(
  SELECT 1 FROM mysql.procs_priv WHERE User='__sdp_hist_internal' AND Host='localhost'
    AND (Db<>'sdp_hist' OR Proc_priv<>'Execute' OR NOT (
      (Routine_type='FUNCTION' AND Routine_name='key_hash') OR
      (Routine_type='PROCEDURE' AND Routine_name='publish'))));
SET @__hist_private_owner=@__hist_private_owner AND NOT EXISTS(
  SELECT 1 FROM mysql.role_edges WHERE (TO_USER='__sdp_hist_internal' AND TO_HOST='localhost')
    OR (FROM_USER='__sdp_hist_internal' AND FROM_HOST='localhost'));
SET @__hist_private_owner=@__hist_private_owner AND NOT EXISTS(
  SELECT 1 FROM mysql.default_roles WHERE (USER='__sdp_hist_internal' AND HOST='localhost')
    OR (DEFAULT_ROLE_USER='__sdp_hist_internal' AND DEFAULT_ROLE_HOST='localhost'));
SET @__hist_private_owner=@__hist_private_owner AND NOT EXISTS(
  SELECT 1 FROM mysql.proxies_priv WHERE (User='__sdp_hist_internal' AND Host='localhost')
    OR (Proxied_user='__sdp_hist_internal' AND Proxied_host='localhost'));
SET @__hist_private_assert=IF(@__hist_private_owner,'DO 0',
  'SELECT * FROM information_schema.HIST_PRIVATE_PUBLISHER_ACCOUNT_COLLISION');
PREPARE __hist_private_check FROM @__hist_private_assert;
EXECUTE __hist_private_check;
DEALLOCATE PREPARE __hist_private_check;
SET @__hist_private_owner=NULL,@__hist_private_assert=NULL,@__hist_private_grantee=NULL;
CREATE TABLE IF NOT EXISTS sdp_hist.identity (
  singleton TINYINT PRIMARY KEY, lineage CHAR(32) CHARACTER SET ascii NOT NULL,
  server_identity CHAR(32) CHARACTER SET ascii NOT NULL, catalog_version INT NOT NULL
) ENGINE=InnoDB;
INSERT IGNORE INTO sdp_hist.identity VALUES(1,REPLACE(UUID(),'-',''),REPLACE(@@server_uuid,'-',''),1);
CREATE TABLE IF NOT EXISTS sdp_hist.branches (
  name VARCHAR(128) PRIMARY KEY, head CHAR(32) CHARACTER SET ascii NULL
) ENGINE=InnoDB;
INSERT IGNORE INTO sdp_hist.branches VALUES('main',NULL);
CREATE TABLE IF NOT EXISTS sdp_hist.revisions (
  sequence BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  revision CHAR(32) CHARACTER SET ascii NOT NULL UNIQUE,
  parent CHAR(32) CHARACTER SET ascii NULL,
  parent2 CHAR(32) CHARACTER SET ascii NULL,
  lineage CHAR(32) CHARACTER SET ascii NOT NULL,
  server_identity CHAR(32) CHARACTER SET ascii NOT NULL,
  branch VARCHAR(128) NOT NULL, kind VARCHAR(24) NOT NULL DEFAULT 'data',
  session_id CHAR(32) CHARACTER SET ascii NULL,
  origin_session_id CHAR(32) CHARACTER SET ascii NULL,
  read_base_revision CHAR(32) CHARACTER SET ascii NULL,
  actor VARCHAR(576) NOT NULL, observed_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  summary VARCHAR(512) NOT NULL, change_count INT UNSIGNED NOT NULL
) ENGINE=InnoDB;
-- Idempotent additive migration. Existing revisions retain their one parent;
-- no merge parent is invented for an already published transaction.
SET @__hist_parent2_ddl=IF(EXISTS(SELECT 1 FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA='sdp_hist' AND TABLE_NAME='revisions' AND COLUMN_NAME='parent2'),
  'DO 0','ALTER TABLE sdp_hist.revisions ADD COLUMN parent2 CHAR(32) CHARACTER SET ascii NULL AFTER parent');
PREPARE __hist_parent2_migration FROM @__hist_parent2_ddl;
EXECUTE __hist_parent2_migration;
DEALLOCATE PREPARE __hist_parent2_migration;
SET @__hist_parent2_ddl=NULL;
-- Nullable audit expansion preserves old revision content and identity.
SET @__hist_origin_ddl=IF(EXISTS(SELECT 1 FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA='sdp_hist' AND TABLE_NAME='revisions' AND COLUMN_NAME='session_id'),
  'DO 0','ALTER TABLE sdp_hist.revisions ADD COLUMN session_id CHAR(32) CHARACTER SET ascii NULL');
PREPARE __hist_origin_migration FROM @__hist_origin_ddl;
EXECUTE __hist_origin_migration;
DEALLOCATE PREPARE __hist_origin_migration;
SET @__hist_origin_ddl=NULL;
-- Nullable audit expansion preserves old revision content and identity.
SET @__hist_origin_ddl=IF(EXISTS(SELECT 1 FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA='sdp_hist' AND TABLE_NAME='revisions' AND COLUMN_NAME='origin_session_id'),
  'DO 0','ALTER TABLE sdp_hist.revisions ADD COLUMN origin_session_id CHAR(32) CHARACTER SET ascii NULL');
PREPARE __hist_origin_migration FROM @__hist_origin_ddl;
EXECUTE __hist_origin_migration;
DEALLOCATE PREPARE __hist_origin_migration;
SET @__hist_origin_ddl=NULL;
-- Nullable audit expansion preserves old revision content and identity.
SET @__hist_origin_ddl=IF(EXISTS(SELECT 1 FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA='sdp_hist' AND TABLE_NAME='revisions' AND COLUMN_NAME='read_base_revision'),
  'DO 0','ALTER TABLE sdp_hist.revisions ADD COLUMN read_base_revision CHAR(32) CHARACTER SET ascii NULL');
PREPARE __hist_origin_migration FROM @__hist_origin_ddl;
EXECUTE __hist_origin_migration;
DEALLOCATE PREPARE __hist_origin_migration;
SET @__hist_origin_ddl=NULL;
CREATE TABLE IF NOT EXISTS sdp_hist.live_rows (
  object_id VARCHAR(32) CHARACTER SET ascii NOT NULL,
  key_hash CHAR(64) CHARACTER SET ascii NOT NULL,
  row_id CHAR(32) CHARACTER SET ascii NOT NULL,
  PRIMARY KEY(object_id,key_hash), UNIQUE KEY(object_id,row_id)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS sdp_hist.changes (
  revision CHAR(32) CHARACTER SET ascii NOT NULL,
  ordinal INT UNSIGNED NOT NULL,
  object_id VARCHAR(32) CHARACTER SET ascii NOT NULL,
  engine_id VARCHAR(32) CHARACTER SET ascii NULL,
  row_id CHAR(32) CHARACTER SET ascii NOT NULL,
  schema_name VARCHAR(64) NOT NULL, table_name VARCHAR(64) NOT NULL,
  effective_actor VARCHAR(576) NULL,
  transport_actor VARCHAR(576) NULL,
  logical_call_id VARCHAR(128) CHARACTER SET ascii NULL,
  schema_signature CHAR(64) CHARACTER SET ascii NOT NULL,
  operation VARCHAR(8) NOT NULL,
  key_columns JSON NOT NULL, definition JSON NOT NULL,
  before_image JSON NULL, after_image JSON NULL,
  PRIMARY KEY(revision,ordinal), KEY(object_id,row_id),
  CONSTRAINT hist_changes_revision FOREIGN KEY(revision) REFERENCES sdp_hist.revisions(revision)
) ENGINE=InnoDB;
-- Audit attribution is additive: old revisions have no fabricated tool call.
SET @__hist_audit_ddl=IF(EXISTS(SELECT 1 FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA='sdp_hist' AND TABLE_NAME='changes' AND COLUMN_NAME='transport_actor'),
  'DO 0','ALTER TABLE sdp_hist.changes ADD COLUMN transport_actor VARCHAR(576) NULL AFTER effective_actor');
PREPARE __hist_audit_migration FROM @__hist_audit_ddl;
EXECUTE __hist_audit_migration;
DEALLOCATE PREPARE __hist_audit_migration;
SET @__hist_audit_ddl=IF(EXISTS(SELECT 1 FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA='sdp_hist' AND TABLE_NAME='changes' AND COLUMN_NAME='logical_call_id'),
  'DO 0','ALTER TABLE sdp_hist.changes ADD COLUMN logical_call_id VARCHAR(128) CHARACTER SET ascii NULL AFTER transport_actor');
PREPARE __hist_audit_migration FROM @__hist_audit_ddl;
EXECUTE __hist_audit_migration;
DEALLOCATE PREPARE __hist_audit_migration;
SET @__hist_audit_ddl=NULL;
CREATE TABLE IF NOT EXISTS sdp_hist.plans (
  plan_id CHAR(32) CHARACTER SET ascii PRIMARY KEY,
  actor VARCHAR(576) NOT NULL,kind VARCHAR(16) NOT NULL,
  target_revision CHAR(32) CHARACTER SET ascii NOT NULL,
  base_revision CHAR(32) CHARACTER SET ascii NULL,
  document JSON NOT NULL,document_hash CHAR(64) CHARACTER SET ascii NOT NULL,
  created_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  expires_at TIMESTAMP(6) NOT NULL
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS sdp_hist.receipts (
  plan_id CHAR(32) CHARACTER SET ascii PRIMARY KEY,
  actor VARCHAR(576) NOT NULL,connection_id BIGINT UNSIGNED NOT NULL,
  revision CHAR(32) CHARACTER SET ascii NULL,result JSON NULL,
  message VARCHAR(512) NOT NULL DEFAULT '',
  CONSTRAINT hist_receipt_plan FOREIGN KEY(plan_id) REFERENCES sdp_hist.plans(plan_id)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS sdp_hist.events (
  position BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  event_id CHAR(32) CHARACTER SET ascii NOT NULL UNIQUE,
  revision CHAR(32) CHARACTER SET ascii NOT NULL,
  branch VARCHAR(128) NOT NULL,kind VARCHAR(24) NOT NULL,
  target_revision CHAR(32) CHARACTER SET ascii NULL,
  objects JSON NOT NULL,object_count INT UNSIGNED NOT NULL,
  observed_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  CONSTRAINT hist_event_revision FOREIGN KEY(revision) REFERENCES sdp_hist.revisions(revision)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS sdp_hist.consumers (
  actor VARCHAR(576) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
  consumer VARCHAR(128) NOT NULL,acked_position BIGINT UNSIGNED NOT NULL DEFAULT 0,
  sent_position BIGINT UNSIGNED NOT NULL DEFAULT 0,
  PRIMARY KEY(actor,consumer)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS sdp_hist.tags (
  name VARCHAR(128) PRIMARY KEY,revision CHAR(32) CHARACTER SET ascii NOT NULL,
  actor VARCHAR(576) NOT NULL,created_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  CONSTRAINT hist_tag_revision FOREIGN KEY(revision) REFERENCES sdp_hist.revisions(revision)
) ENGINE=InnoDB;

-- BEGIN HIST MANAGED GRANT SNAPSHOT
-- Run on a dedicated administrator connection and stop on the first error.
-- A component namespace author cannot replace this mysql-schema helper.
SET @__hist_grants_helper_ok=NOT EXISTS(SELECT 1 FROM information_schema.ROUTINES
  WHERE ROUTINE_SCHEMA='mysql' AND ROUTINE_NAME='__sdp_hist_catalog_restore_grants_v1'
    AND (ROUTINE_TYPE<>'PROCEDURE' OR DEFINER<>'__sdp_hist_internal@localhost' OR SECURITY_TYPE<>'INVOKER'));
SET @__hist_grants_assert=IF(@__hist_grants_helper_ok,'DO 0',
  'SELECT * FROM information_schema.HIST_ROUTINE_RESTORE_HELPER_COLLISION');
PREPARE __hist_grants_check FROM @__hist_grants_assert;
EXECUTE __hist_grants_check;
DEALLOCATE PREPARE __hist_grants_check;
CREATE TEMPORARY TABLE sdp_hist.__saved_catalog_routine_grants_v1 AS
  SELECT p.User,p.Host,p.Routine_name,p.Routine_type,CAST(p.Proc_priv AS CHAR(128)) privileges,
    SHA2(CAST(JSON_OBJECT('plugin',u.plugin,'authentication_string',u.authentication_string,'locked',u.account_locked,'attributes',u.User_attributes) AS CHAR),256) account_fingerprint
  FROM mysql.procs_priv p JOIN mysql.user u ON BINARY u.User=BINARY p.User AND BINARY u.Host=BINARY p.Host
  WHERE p.Db='sdp_hist' AND ((Routine_type='FUNCTION' AND Routine_name='key_hash') OR (Routine_type='PROCEDURE' AND Routine_name='publish') OR (Routine_type='PROCEDURE' AND Routine_name='command'))
    AND NOT(BINARY p.User=BINARY '__sdp_hist_internal' AND BINARY p.Host=BINARY 'localhost');
DELIMITER $$
DROP PROCEDURE IF EXISTS mysql.__sdp_hist_catalog_restore_grants_v1$$
CREATE DEFINER='__sdp_hist_internal'@'localhost' PROCEDURE mysql.__sdp_hist_catalog_restore_grants_v1()
SQL SECURITY INVOKER
BEGIN
  DECLARE user_value VARCHAR(128); DECLARE host_value VARCHAR(1024); DECLARE routine_value VARCHAR(64);
  DECLARE type_value VARCHAR(16); DECLARE privileges_value VARCHAR(128); DECLARE grant_value VARCHAR(128);
  DECLARE account_hash CHAR(64); DECLARE done BOOLEAN DEFAULT FALSE;
  DECLARE saved_grants CURSOR FOR SELECT User,Host,Routine_name,Routine_type,privileges,account_fingerprint FROM sdp_hist.__saved_catalog_routine_grants_v1;
  DECLARE CONTINUE HANDLER FOR NOT FOUND SET done=TRUE;
  OPEN saved_grants;
  grant_loop: LOOP
    FETCH saved_grants INTO user_value,host_value,routine_value,type_value,privileges_value,account_hash;
    IF done THEN LEAVE grant_loop; END IF;
    IF NOT((type_value='FUNCTION' AND routine_value='key_hash') OR (type_value='PROCEDURE' AND routine_value='publish') OR (type_value='PROCEDURE' AND routine_value='command')) OR NOT(account_hash<=>(SELECT SHA2(CAST(JSON_OBJECT('plugin',u.plugin,'authentication_string',u.authentication_string,'locked',u.account_locked,'attributes',u.User_attributes) AS CHAR),256) FROM mysql.user u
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
-- END HIST MANAGED GRANT SNAPSHOT

DELIMITER $$
DROP FUNCTION IF EXISTS sdp_hist.key_hash$$
CREATE DEFINER='__sdp_hist_internal'@'localhost' FUNCTION sdp_hist.key_hash(p_image JSON,p_columns JSON) RETURNS CHAR(64)
DETERMINISTIC NO SQL SQL SECURITY INVOKER
BEGIN
  DECLARE i INT DEFAULT 0;
  DECLARE k VARCHAR(64);
  DECLARE value_doc JSON DEFAULT JSON_ARRAY();
  IF p_image IS NULL OR JSON_TYPE(p_image)='NULL' THEN RETURN NULL; END IF;
  WHILE i<JSON_LENGTH(p_columns) DO
    SET k=JSON_UNQUOTE(JSON_EXTRACT(p_columns,CONCAT('$[',i,']')));
    SET value_doc=JSON_ARRAY_APPEND(value_doc,'$',JSON_EXTRACT(p_image,CONCAT('$.',JSON_QUOTE(k),'.hex')));
    SET i=i+1;
  END WHILE;
  RETURN SHA2(CAST(value_doc AS CHAR),256);
END$$

DROP PROCEDURE IF EXISTS sdp_hist.publish$$
CREATE DEFINER='__sdp_hist_internal'@'localhost' PROCEDURE sdp_hist.publish(IN p_actor VARCHAR(576),IN p_changes JSON)
SQL SECURITY INVOKER
BEGIN
  DECLARE rev CHAR(32) CHARACTER SET ascii;
  DECLARE parent_rev CHAR(32) CHARACTER SET ascii;
  DECLARE lineage_id CHAR(32) CHARACTER SET ascii;
  DECLARE server_id CHAR(32) CHARACTER SET ascii;
  DECLARE i INT DEFAULT 0;
  DECLARE c JSON;
  DECLARE before_doc JSON;
  DECLARE after_doc JSON;
  DECLARE columns_doc JSON;
  -- Match the indexed catalog identifiers so the optimizer uses their keys
  -- even when the caller leaves SQL_SAFE_UPDATES enabled.
  DECLARE object_key VARCHAR(32) CHARACTER SET ascii;
  DECLARE previous_key CHAR(64) CHARACTER SET ascii;
  DECLARE next_key CHAR(64) CHARACTER SET ascii;
  DECLARE stable_row CHAR(32) CHARACTER SET ascii;
  DECLARE apply_plan CHAR(32) CHARACTER SET ascii;
  DECLARE revision_kind VARCHAR(24) DEFAULT 'data';
  DECLARE revision_summary VARCHAR(512);
  IF p_changes IS NULL OR JSON_TYPE(p_changes)<>'ARRAY' OR JSON_LENGTH(p_changes)=0 THEN
    SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62007,MESSAGE_TEXT='620007: HIST empty write set';
  END IF;
  SELECT lineage,server_identity INTO lineage_id,server_id FROM sdp_hist.identity WHERE singleton=1;
  -- A copied history lineage remains the same lineage. A new server UUID must
  -- not inherit the source server's audit identity from the copied catalog.
  SET server_id=REPLACE(@@server_uuid,'-','');
  IF lineage_id IS NULL THEN
    SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62008,MESSAGE_TEXT='620008: HIST catalog identity missing';
  END IF;
  SELECT head INTO parent_rev FROM sdp_hist.branches WHERE name='main' FOR UPDATE;
  SELECT plan_id INTO apply_plan FROM sdp_hist.receipts
    WHERE actor=p_actor AND connection_id=CONNECTION_ID() AND revision IS NULL LIMIT 1 FOR UPDATE;
  SET revision_summary=CONCAT(JSON_LENGTH(p_changes),' row operation(s)');
  IF apply_plan IS NOT NULL THEN
    SELECT p.kind,IF(r.message='',CONCAT('HIST ',UPPER(p.kind),' ',p.target_revision),r.message)
      INTO revision_kind,revision_summary FROM sdp_hist.plans p JOIN sdp_hist.receipts r USING(plan_id) WHERE p.plan_id=apply_plan;
    IF (SELECT JSON_LENGTH(JSON_EXTRACT(document,'$.changes')) FROM sdp_hist.plans WHERE plan_id=apply_plan)<>JSON_LENGTH(p_changes) OR
       EXISTS(SELECT 1 FROM sdp_hist.plans p,
         JSON_TABLE(p.document,'$.changes[*]' COLUMNS(object_id VARCHAR(32) PATH '$.object_id',expected JSON PATH '$.expected',desired JSON PATH '$.desired')) s
         WHERE p.plan_id=apply_plan AND NOT EXISTS(
           SELECT 1 FROM JSON_TABLE(p_changes,'$[*]' COLUMNS(object_id VARCHAR(32) PATH '$.object_id',before_doc JSON PATH '$.before',after_doc JSON PATH '$.after')) c
           WHERE c.object_id=s.object_id AND c.before_doc<=>s.expected AND c.after_doc<=>s.desired)) THEN
      SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62032,MESSAGE_TEXT='620032: HIST actual apply write set differs from immutable plan';
    END IF;
  END IF;
  SET rev=REPLACE(UUID(),'-','');
  INSERT INTO sdp_hist.revisions(revision,parent,lineage,server_identity,branch,actor,summary,change_count,kind)
    VALUES(rev,parent_rev,lineage_id,server_id,'main',p_actor,revision_summary,JSON_LENGTH(p_changes),revision_kind);
  WHILE i<JSON_LENGTH(p_changes) DO
    SET c=JSON_EXTRACT(p_changes,CONCAT('$[',i,']'));
    SET before_doc=JSON_EXTRACT(c,'$.before'),after_doc=JSON_EXTRACT(c,'$.after');
    SET columns_doc=JSON_EXTRACT(c,'$.key_columns'),object_key=JSON_UNQUOTE(JSON_EXTRACT(c,'$.object_id'));
    SET previous_key=sdp_hist.key_hash(before_doc,columns_doc),next_key=sdp_hist.key_hash(after_doc,columns_doc);
    SET stable_row=NULL;
    IF previous_key IS NOT NULL THEN
      SELECT row_id INTO stable_row FROM sdp_hist.live_rows WHERE object_id=object_key AND key_hash=previous_key FOR UPDATE;
    END IF;
    IF stable_row IS NULL AND apply_plan IS NOT NULL AND previous_key IS NULL THEN
      SELECT s.row_id INTO stable_row FROM sdp_hist.plans p,
        JSON_TABLE(p.document,'$.changes[*]' COLUMNS(row_id CHAR(32) PATH '$.row_id',object_id VARCHAR(32) PATH '$.object_id',desired JSON PATH '$.desired')) s
        WHERE p.plan_id=apply_plan AND s.object_id=object_key AND s.desired=after_doc LIMIT 1;
    END IF;
    IF stable_row IS NULL THEN SET stable_row=REPLACE(UUID(),'-',''); END IF;
    IF previous_key IS NOT NULL THEN
      DELETE FROM sdp_hist.live_rows WHERE object_id=object_key AND key_hash=previous_key;
    END IF;
    IF next_key IS NOT NULL THEN
      INSERT INTO sdp_hist.live_rows VALUES(object_key,next_key,stable_row);
    END IF;
    INSERT INTO sdp_hist.changes(revision,ordinal,object_id,engine_id,row_id,schema_name,table_name,effective_actor,transport_actor,logical_call_id,schema_signature,operation,key_columns,definition,before_image,after_image)
    VALUES(rev,i,object_key,JSON_UNQUOTE(JSON_EXTRACT(c,'$.engine_id')),stable_row,
      JSON_UNQUOTE(JSON_EXTRACT(c,'$.schema')),JSON_UNQUOTE(JSON_EXTRACT(c,'$.table')),
      JSON_UNQUOTE(JSON_EXTRACT(c,'$.effective_actor')),
      NULLIF(JSON_UNQUOTE(JSON_EXTRACT(c,'$.transport_actor')),'null'),NULLIF(JSON_UNQUOTE(JSON_EXTRACT(c,'$.logical_call_id')),'null'),
      SHA2(CAST(JSON_EXTRACT(c,'$.definition') AS CHAR),256),JSON_UNQUOTE(JSON_EXTRACT(c,'$.operation')),
      columns_doc,JSON_EXTRACT(c,'$.definition'),NULLIF(before_doc,CAST('null' AS JSON)),NULLIF(after_doc,CAST('null' AS JSON)));
    SET i=i+1;
  END WHILE;
  UPDATE sdp_hist.branches SET head=rev WHERE name='main';
  INSERT INTO sdp_hist.events(event_id,revision,branch,kind,target_revision,objects,object_count)
    SELECT REPLACE(UUID(),'-',''),rev,'main',revision_kind,
      (SELECT target_revision FROM sdp_hist.plans WHERE plan_id=apply_plan),
      COALESCE((SELECT JSON_ARRAYAGG(JSON_OBJECT('schema',o.schema_name,'table',o.table_name,'object_id',o.object_id)) FROM (
        SELECT DISTINCT schema_name,table_name,object_id
        FROM sdp_hist.changes WHERE revision=rev ORDER BY object_id LIMIT 64) o),JSON_ARRAY()),
      (SELECT COUNT(DISTINCT object_id) FROM sdp_hist.changes WHERE revision=rev);
  IF apply_plan IS NOT NULL THEN
    UPDATE sdp_hist.receipts SET revision=rev,result=JSON_OBJECT('plan_id',apply_plan,'revision',rev,'replayed',FALSE)
      WHERE plan_id=apply_plan AND actor=p_actor AND revision IS NULL;
  END IF;
END$$

DROP PROCEDURE IF EXISTS sdp_hist.command$$
CREATE DEFINER='__sdp_hist_internal'@'localhost' PROCEDURE sdp_hist.command(IN p_command VARCHAR(24),IN p_first LONGTEXT,IN p_second LONGTEXT,IN p_limit VARCHAR(64))
SQL SECURITY INVOKER
main: BEGIN
  DECLARE result_doc JSON;
  DECLARE first_seq BIGINT UNSIGNED;
  DECLARE second_seq BIGINT UNSIGNED;
  DECLARE effective_limit INT;
  IF p_limit IS NULL OR NOT REGEXP_LIKE(p_limit,'^[1-9][0-9]{0,2}$','c') OR CAST(p_limit AS UNSIGNED)>500 THEN
    SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62016,MESSAGE_TEXT='620016: HIST LIMIT must be an integer between 1 and 500';
  END IF;
  SET effective_limit=CAST(p_limit AS UNSIGNED);
  IF p_command IN('show','diff','revert_preview','restore_preview','apply') AND
     (p_first IS NULL OR NOT(REGEXP_LIKE(p_first,'^[0-9a-f]{32}$','c') OR (p_command IN('show','diff') AND p_first='last') OR (p_command='diff' AND p_first='0'))) THEN
    SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62015,MESSAGE_TEXT='620015: HIST ID expression must produce a 32 character UUID';
  END IF;
  IF (p_command='diff' AND (p_second IS NULL OR NOT(REGEXP_LIKE(p_second,'^[0-9a-f]{32}$','c') OR p_second IN('0','last')))) OR
     (p_command='restore_preview' AND (p_second IS NULL OR NOT REGEXP_LIKE(p_second,'^[0-9a-f]{32}$','c'))) THEN
    SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62015,MESSAGE_TEXT='620015: HIST ID expression must produce a 32 character UUID';
  END IF;
  IF p_command='revert_preview' THEN
    CALL sdp_hist.preview('revert',p_first,NULL); LEAVE main;
  ELSEIF p_command='restore_preview' THEN
    CALL sdp_hist.preview('restore',p_first,p_second); LEAVE main;
  ELSEIF p_command='apply' THEN
    CALL sdp_hist.apply_plan(p_first,p_second); LEAVE main;
  ELSEIF p_command='status' THEN
    SELECT JSON_OBJECT('branch','main','head',b.head,'lineage',i.lineage,'server_identity',REPLACE(@@server_uuid,'-',''),
      'capture','native-handler-transaction','scope','InnoDB DML','catalog_version',i.catalog_version,
      'capabilities',JSON_OBJECT('log',TRUE,'show',TRUE,'diff',TRUE,
        'preview',EXISTS(SELECT 1 FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA='sdp_hist' AND ROUTINE_NAME='preview' AND ROUTINE_TYPE='PROCEDURE'),
        'apply',EXISTS(SELECT 1 FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA='sdp_hist' AND ROUTINE_NAME='apply_plan' AND ROUTINE_TYPE='PROCEDURE'),
        'branches',FALSE,'remote',FALSE,'merge',FALSE,'sync',FALSE))
      INTO result_doc FROM sdp_hist.identity i JOIN sdp_hist.branches b ON b.name='main' WHERE i.singleton=1;
  ELSEIF p_command='log' THEN
    SELECT JSON_OBJECT('revisions',COALESCE(JSON_ARRAYAGG(v.document),JSON_ARRAY()),'next_cursor',NULL) INTO result_doc
    FROM (SELECT JSON_OBJECT('revision',revision,'parents',IF(parent IS NULL,JSON_ARRAY(),IF(parent2 IS NULL,JSON_ARRAY(parent),JSON_ARRAY(parent,parent2))),
      'sequence',sequence,'kind',kind,'actor',actor,'committed_at',observed_at,'summary',summary,'branch',branch,
      'change_count',change_count) document FROM sdp_hist.revisions ORDER BY sequence DESC LIMIT effective_limit) v;
  ELSEIF p_command='show' THEN
    IF p_first='last' THEN SELECT revision INTO p_first FROM sdp_hist.revisions ORDER BY sequence DESC LIMIT 1; END IF;
    SELECT JSON_OBJECT('revision',r.revision,'parents',IF(r.parent IS NULL,JSON_ARRAY(),IF(r.parent2 IS NULL,JSON_ARRAY(r.parent),JSON_ARRAY(r.parent,r.parent2))),
      'kind',r.kind,'actor',r.actor,'committed_at',r.observed_at,'summary',r.summary,'branch',r.branch,
      'changes',COALESCE((SELECT JSON_ARRAYAGG(JSON_OBJECT('ordinal',c.ordinal,'schema',c.schema_name,'table',c.table_name,
        'object_id',c.object_id,'engine_id',c.engine_id,'row_id',c.row_id,'effective_actor',c.effective_actor,
        'transport_actor',c.transport_actor,'logical_call_id',c.logical_call_id,'schema_signature',c.schema_signature,'operation',c.operation,
        'key_columns',c.key_columns,'definition',c.definition,'before',c.before_image,'after',c.after_image)) FROM sdp_hist.changes c WHERE c.revision=r.revision),JSON_ARRAY()),
      'jobs',JSON_ARRAY(),'external_effects',JSON_ARRAY()) INTO result_doc FROM sdp_hist.revisions r WHERE r.revision=p_first;
    IF result_doc IS NULL THEN SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62009,MESSAGE_TEXT='620009: HIST revision not found'; END IF;
  ELSEIF p_command='diff' THEN
    SET first_seq=0,second_seq=0;
    IF p_first='last' THEN SELECT COALESCE(MAX(sequence),0) INTO first_seq FROM sdp_hist.revisions;
    ELSEIF p_first<>'0' THEN SELECT sequence INTO first_seq FROM sdp_hist.revisions WHERE revision=p_first; END IF;
    IF p_second='last' THEN SELECT MAX(sequence) INTO second_seq FROM sdp_hist.revisions;
    ELSEIF p_second<>'0' THEN SELECT sequence INTO second_seq FROM sdp_hist.revisions WHERE revision=p_second; END IF;
    IF (p_first<>'0' AND first_seq=0) OR (p_second NOT IN ('0','last') AND second_seq=0) THEN
      SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62009,MESSAGE_TEXT='620009: HIST revision not found';
    END IF;
    WITH ordered AS (
      SELECT c.*,r.sequence,
        ROW_NUMBER() OVER(PARTITION BY object_id,row_id ORDER BY r.sequence DESC,ordinal DESC) last_rank
      FROM sdp_hist.changes c JOIN sdp_hist.revisions r USING(revision) WHERE r.sequence<=GREATEST(first_seq,second_seq)
    ), keys_doc AS (
      SELECT object_id,row_id,schema_name,table_name FROM ordered WHERE last_rank=1
    ), states AS (
      SELECT k.object_id,k.row_id,k.schema_name,k.table_name,
      CASE WHEN EXISTS(SELECT 1 FROM ordered c WHERE c.object_id=k.object_id AND c.row_id=k.row_id AND c.sequence<=first_seq)
        THEN (SELECT c.after_image FROM ordered c WHERE c.object_id=k.object_id AND c.row_id=k.row_id AND c.sequence<=first_seq ORDER BY c.sequence DESC,c.ordinal DESC LIMIT 1)
        ELSE (SELECT c.before_image FROM ordered c WHERE c.object_id=k.object_id AND c.row_id=k.row_id ORDER BY c.sequence,c.ordinal LIMIT 1) END before_doc,
      CASE WHEN EXISTS(SELECT 1 FROM ordered c WHERE c.object_id=k.object_id AND c.row_id=k.row_id AND c.sequence<=second_seq)
        THEN (SELECT c.after_image FROM ordered c WHERE c.object_id=k.object_id AND c.row_id=k.row_id AND c.sequence<=second_seq ORDER BY c.sequence DESC,c.ordinal DESC LIMIT 1)
        ELSE (SELECT c.before_image FROM ordered c WHERE c.object_id=k.object_id AND c.row_id=k.row_id ORDER BY c.sequence,c.ordinal LIMIT 1) END after_doc
      FROM keys_doc k
    )
    SELECT JSON_OBJECT('from',p_first,'to',p_second,'changes',COALESCE(JSON_ARRAYAGG(JSON_OBJECT(
      'object_id',k.object_id,'row_id',k.row_id,
      'schema',k.schema_name,'table',k.table_name,
      'before',k.before_doc,'after',k.after_doc)),JSON_ARRAY()))
      INTO result_doc FROM states k WHERE NOT(k.before_doc<=>k.after_doc);
  ELSE
    SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62010,MESSAGE_TEXT='620010: HIST command is not implemented in this native catalog';
  END IF;
  SELECT result_doc AS hist;
END$$
DELIMITER ;

-- Fixed object grants avoid database-name wildcard expansion and routine DDL.
GRANT SELECT ON sdp_hist.identity TO '__sdp_hist_internal'@'localhost';
GRANT SELECT,UPDATE ON sdp_hist.branches TO '__sdp_hist_internal'@'localhost';
GRANT SELECT,INSERT ON sdp_hist.revisions TO '__sdp_hist_internal'@'localhost';
GRANT SELECT,INSERT ON sdp_hist.changes TO '__sdp_hist_internal'@'localhost';
GRANT SELECT,INSERT,DELETE ON sdp_hist.live_rows TO '__sdp_hist_internal'@'localhost';
GRANT SELECT ON sdp_hist.plans TO '__sdp_hist_internal'@'localhost';
GRANT SELECT,UPDATE ON sdp_hist.receipts TO '__sdp_hist_internal'@'localhost';
GRANT INSERT ON sdp_hist.events TO '__sdp_hist_internal'@'localhost';
GRANT EXECUTE ON FUNCTION sdp_hist.key_hash TO '__sdp_hist_internal'@'localhost';
GRANT EXECUTE ON PROCEDURE sdp_hist.publish TO '__sdp_hist_internal'@'localhost';

-- BEGIN HIST MANAGED GRANT RESTORE
CALL mysql.__sdp_hist_catalog_restore_grants_v1();
DROP PROCEDURE mysql.__sdp_hist_catalog_restore_grants_v1;
DROP TEMPORARY TABLE sdp_hist.__saved_catalog_routine_grants_v1;
SET @__hist_restore_grant=NULL;
-- END HIST MANAGED GRANT RESTORE
