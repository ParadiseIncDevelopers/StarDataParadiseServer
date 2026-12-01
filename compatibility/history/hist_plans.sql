-- Install after hist_catalog.sql. Native capture with engine_id is required.
-- No user transaction is committed implicitly by a preview/apply invocation.
-- BEGIN HIST MANAGED GRANT SNAPSHOT
-- Run on a dedicated administrator connection and stop on the first error.
-- A component namespace author cannot replace this mysql-schema helper.
SET @__hist_grants_helper_ok=NOT EXISTS(SELECT 1 FROM information_schema.ROUTINES
  WHERE ROUTINE_SCHEMA='mysql' AND ROUTINE_NAME='__sdp_hist_plans_restore_grants_v1'
    AND (ROUTINE_TYPE<>'PROCEDURE' OR DEFINER<>'__sdp_hist_internal@localhost' OR SECURITY_TYPE<>'INVOKER'));
SET @__hist_grants_assert=IF(@__hist_grants_helper_ok,'DO 0',
  'SELECT * FROM information_schema.HIST_ROUTINE_RESTORE_HELPER_COLLISION');
PREPARE __hist_grants_check FROM @__hist_grants_assert;
EXECUTE __hist_grants_check;
DEALLOCATE PREPARE __hist_grants_check;
CREATE TEMPORARY TABLE sdp_hist.__saved_plans_routine_grants_v1 AS
  SELECT p.User,p.Host,p.Routine_name,p.Routine_type,CAST(p.Proc_priv AS CHAR(128)) privileges,
    SHA2(CAST(JSON_OBJECT('plugin',u.plugin,'authentication_string',u.authentication_string,'locked',u.account_locked,'attributes',u.User_attributes) AS CHAR),256) account_fingerprint
  FROM mysql.procs_priv p JOIN mysql.user u ON BINARY u.User=BINARY p.User AND BINARY u.Host=BINARY p.Host
  WHERE p.Db='sdp_hist' AND ((Routine_type='FUNCTION' AND Routine_name='ident_sql') OR (Routine_type='FUNCTION' AND Routine_name='value_sql') OR (Routine_type='FUNCTION' AND Routine_name='image_predicate') OR (Routine_type='FUNCTION' AND Routine_name='source_fingerprint') OR (Routine_type='FUNCTION' AND Routine_name='step_sql') OR (Routine_type='PROCEDURE' AND Routine_name='check_source') OR (Routine_type='PROCEDURE' AND Routine_name='preview') OR (Routine_type='PROCEDURE' AND Routine_name='apply_plan'))
    AND NOT(BINARY p.User=BINARY '__sdp_hist_internal' AND BINARY p.Host=BINARY 'localhost');
DELIMITER $$
DROP PROCEDURE IF EXISTS mysql.__sdp_hist_plans_restore_grants_v1$$
CREATE DEFINER='__sdp_hist_internal'@'localhost' PROCEDURE mysql.__sdp_hist_plans_restore_grants_v1()
SQL SECURITY INVOKER
BEGIN
  DECLARE user_value VARCHAR(128); DECLARE host_value VARCHAR(1024); DECLARE routine_value VARCHAR(64);
  DECLARE type_value VARCHAR(16); DECLARE privileges_value VARCHAR(128); DECLARE grant_value VARCHAR(128);
  DECLARE account_hash CHAR(64); DECLARE done BOOLEAN DEFAULT FALSE;
  DECLARE saved_grants CURSOR FOR SELECT User,Host,Routine_name,Routine_type,privileges,account_fingerprint FROM sdp_hist.__saved_plans_routine_grants_v1;
  DECLARE CONTINUE HANDLER FOR NOT FOUND SET done=TRUE;
  OPEN saved_grants;
  grant_loop: LOOP
    FETCH saved_grants INTO user_value,host_value,routine_value,type_value,privileges_value,account_hash;
    IF done THEN LEAVE grant_loop; END IF;
    IF NOT((type_value='FUNCTION' AND routine_value='ident_sql') OR (type_value='FUNCTION' AND routine_value='value_sql') OR (type_value='FUNCTION' AND routine_value='image_predicate') OR (type_value='FUNCTION' AND routine_value='source_fingerprint') OR (type_value='FUNCTION' AND routine_value='step_sql') OR (type_value='PROCEDURE' AND routine_value='check_source') OR (type_value='PROCEDURE' AND routine_value='preview') OR (type_value='PROCEDURE' AND routine_value='apply_plan')) OR NOT(account_hash<=>(SELECT SHA2(CAST(JSON_OBJECT('plugin',u.plugin,'authentication_string',u.authentication_string,'locked',u.account_locked,'attributes',u.User_attributes) AS CHAR),256) FROM mysql.user u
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
DROP FUNCTION IF EXISTS sdp_hist.ident_sql$$
CREATE DEFINER='__sdp_hist_internal'@'localhost' FUNCTION sdp_hist.ident_sql(p_name VARCHAR(64)) RETURNS TEXT
DETERMINISTIC NO SQL SQL SECURITY INVOKER
RETURN CONCAT('`',REPLACE(p_name,'`','``'),'`')$$

DROP FUNCTION IF EXISTS sdp_hist.value_sql$$
CREATE DEFINER='__sdp_hist_internal'@'localhost' FUNCTION sdp_hist.value_sql(p_value JSON) RETURNS LONGTEXT
DETERMINISTIC NO SQL SQL SECURITY INVOKER
BEGIN
  DECLARE h LONGTEXT; DECLARE cs VARCHAR(64); DECLARE t INT;
  IF p_value IS NULL OR JSON_TYPE(p_value)='NULL' THEN RETURN 'NULL'; END IF;
  SET h=JSON_UNQUOTE(JSON_EXTRACT(p_value,'$.hex')),cs=JSON_UNQUOTE(JSON_EXTRACT(p_value,'$.charset')),
      t=JSON_EXTRACT(p_value,'$.type');
  IF h IS NULL OR MOD(CHAR_LENGTH(h),2)<>0 OR NOT REGEXP_LIKE(h,'^[0-9a-f]*$','c') OR
     cs IS NULL OR NOT REGEXP_LIKE(cs,'^[a-zA-Z0-9_]+$','c') OR t NOT IN (1,2,3,8,9,10,11,12,13,14,18,19,246,15,247,248,249,250,251,252,253,254) THEN
    SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62027,MESSAGE_TEXT='620027: HIST plan image type is unsupported';
  END IF;
  RETURN CONCAT('CONVERT(X',CHAR(39),h,CHAR(39),' USING ',IF(t IN(1,2,3,8,9,10,11,12,13,14,18,19,246),'ascii',cs),')');
END$$

DROP FUNCTION IF EXISTS sdp_hist.image_predicate$$
CREATE DEFINER='__sdp_hist_internal'@'localhost' FUNCTION sdp_hist.image_predicate(p_image JSON,p_columns JSON) RETURNS LONGTEXT
DETERMINISTIC NO SQL SQL SECURITY INVOKER
BEGIN
  DECLARE i INT DEFAULT 0; DECLARE k VARCHAR(64); DECLARE v JSON;
  DECLARE result_text LONGTEXT DEFAULT ''; DECLARE validation_text LONGTEXT;
  IF p_columns IS NULL THEN SET p_columns=JSON_KEYS(p_image); END IF;
  WHILE i<JSON_LENGTH(p_columns) DO
    SET k=JSON_UNQUOTE(JSON_EXTRACT(p_columns,CONCAT('$[',i,']'))),v=JSON_EXTRACT(p_image,CONCAT('$.',JSON_QUOTE(k)));
    SET validation_text=sdp_hist.value_sql(v);
    IF i>0 THEN SET result_text=CONCAT(result_text,' AND '); END IF;
    IF JSON_TYPE(v)='NULL' OR v IS NULL THEN
      SET result_text=CONCAT(result_text,sdp_hist.ident_sql(k),' IS NULL');
    ELSE
      SET result_text=CONCAT(result_text,'HEX(',IF(JSON_EXTRACT(v,'$.type') IN(1,2,3,8,9,10,11,12,13,14,18,19,246),
        CONCAT('CAST(',sdp_hist.ident_sql(k),' AS CHAR CHARACTER SET ascii)'),sdp_hist.ident_sql(k)),')=',
        CHAR(39),UPPER(JSON_UNQUOTE(JSON_EXTRACT(v,'$.hex'))),CHAR(39));
    END IF;
    SET i=i+1;
  END WHILE;
  IF result_text='' THEN SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62027,MESSAGE_TEXT='620027: HIST empty row predicate'; END IF;
  RETURN result_text;
END$$

DROP FUNCTION IF EXISTS sdp_hist.source_fingerprint$$
CREATE DEFINER='__sdp_hist_internal'@'localhost' FUNCTION sdp_hist.source_fingerprint(p_schema VARCHAR(64),p_table VARCHAR(64)) RETURNS CHAR(64)
READS SQL DATA SQL SECURITY INVOKER
BEGIN
  DECLARE fingerprint CHAR(64);
  SELECT SHA2(CAST(d.document AS CHAR),256) INTO fingerprint FROM (
    SELECT JSON_ARRAYAGG(JSON_ARRAY(COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE,COLLATION_NAME,EXTRA,GENERATION_EXPRESSION,COLUMN_KEY))
      OVER(ORDER BY ORDINAL_POSITION ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING) document
    FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=p_schema AND TABLE_NAME=p_table
  ) d LIMIT 1;
  RETURN fingerprint;
END$$

DROP FUNCTION IF EXISTS sdp_hist.step_sql$$
CREATE DEFINER='__sdp_hist_internal'@'localhost' FUNCTION sdp_hist.step_sql(p_step JSON) RETURNS LONGTEXT
DETERMINISTIC NO SQL SQL SECURITY INVOKER
BEGIN
  DECLARE expected_doc JSON; DECLARE desired_doc JSON; DECLARE columns_doc JSON;
  DECLARE qname TEXT; DECLARE set_text LONGTEXT DEFAULT ''; DECLARE columns_text LONGTEXT DEFAULT '';
  DECLARE values_text LONGTEXT DEFAULT ''; DECLARE i INT DEFAULT 0; DECLARE k VARCHAR(64); DECLARE value_text LONGTEXT;
  SET expected_doc=JSON_EXTRACT(p_step,'$.expected'),desired_doc=JSON_EXTRACT(p_step,'$.desired'),
    qname=CONCAT(sdp_hist.ident_sql(JSON_UNQUOTE(JSON_EXTRACT(p_step,'$.schema'))),'.',sdp_hist.ident_sql(JSON_UNQUOTE(JSON_EXTRACT(p_step,'$.table'))));
  IF JSON_TYPE(desired_doc)='NULL' THEN
    RETURN CONCAT('DELETE FROM ',qname,' WHERE ',sdp_hist.image_predicate(expected_doc,JSON_EXTRACT(p_step,'$.key_columns')),' LIMIT 1');
  END IF;
  SET columns_doc=JSON_KEYS(desired_doc);
  WHILE i<JSON_LENGTH(columns_doc) DO
    SET k=JSON_UNQUOTE(JSON_EXTRACT(columns_doc,CONCAT('$[',i,']'))),
      value_text=sdp_hist.value_sql(JSON_EXTRACT(desired_doc,CONCAT('$.',JSON_QUOTE(k))));
    IF i>0 THEN SET set_text=CONCAT(set_text,','),columns_text=CONCAT(columns_text,','),values_text=CONCAT(values_text,','); END IF;
    SET set_text=CONCAT(set_text,sdp_hist.ident_sql(k),'=',value_text),columns_text=CONCAT(columns_text,sdp_hist.ident_sql(k)),values_text=CONCAT(values_text,value_text),i=i+1;
  END WHILE;
  IF JSON_TYPE(expected_doc)='NULL' THEN RETURN CONCAT('INSERT INTO ',qname,' (',columns_text,') VALUES (',values_text,')'); END IF;
  RETURN CONCAT('UPDATE ',qname,' SET ',set_text,' WHERE ',sdp_hist.image_predicate(expected_doc,JSON_EXTRACT(p_step,'$.key_columns')),' LIMIT 1');
END$$

DROP PROCEDURE IF EXISTS sdp_hist.check_source$$
CREATE DEFINER='__sdp_hist_internal'@'localhost' PROCEDURE sdp_hist.check_source(IN p_step JSON)
SQL SECURITY INVOKER
BEGIN
  DECLARE db_name VARCHAR(64); DECLARE tab_name VARCHAR(64); DECLARE engine_identity VARCHAR(32);
  DECLARE expected_doc JSON; DECLARE desired_doc JSON; DECLARE keys_doc JSON; DECLARE shape_doc JSON;
  DECLARE prepared_flag BOOLEAN DEFAULT FALSE;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN
    IF prepared_flag THEN DEALLOCATE PREPARE __sdp_hist_source_check; END IF;
    SET @__sdp_hist_sql=NULL,@__sdp_hist_matches=NULL; RESIGNAL;
  END;
  SET db_name=JSON_UNQUOTE(JSON_EXTRACT(p_step,'$.schema')),tab_name=JSON_UNQUOTE(JSON_EXTRACT(p_step,'$.table')),
    expected_doc=JSON_EXTRACT(p_step,'$.expected'),desired_doc=JSON_EXTRACT(p_step,'$.desired'),
    keys_doc=JSON_EXTRACT(p_step,'$.key_columns'),shape_doc=JSON_EXTRACT(p_step,'$.definition');
  SET engine_identity=(SELECT CAST(TABLE_ID AS CHAR) FROM information_schema.INNODB_TABLES WHERE NAME=CONCAT(db_name,'/',tab_name));
  IF engine_identity IS NULL OR NOT(engine_identity<=>JSON_UNQUOTE(JSON_EXTRACT(p_step,'$.engine_id'))) THEN
    SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62025,MESSAGE_TEXT='620025: HIST source object identity changed or is unsupported';
  END IF;
  IF NOT(sdp_hist.source_fingerprint(db_name,tab_name)<=>JSON_UNQUOTE(JSON_EXTRACT(p_step,'$.source_fingerprint'))) OR
     EXISTS(SELECT 1 FROM JSON_TABLE(shape_doc,'$[*]' COLUMNS(name VARCHAR(64) PATH '$[0]',sql_type VARCHAR(255) PATH '$[1]',flags BIGINT PATH '$[2]')) f
       LEFT JOIN information_schema.COLUMNS c ON c.TABLE_SCHEMA=db_name AND c.TABLE_NAME=tab_name AND c.COLUMN_NAME=f.name
       WHERE c.COLUMN_NAME IS NULL OR LOWER(c.COLUMN_TYPE)<>LOWER(f.sql_type) OR (f.flags&1)<>(c.IS_NULLABLE='NO')) OR
     (SELECT COUNT(*) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=db_name AND TABLE_NAME=tab_name)<>JSON_LENGTH(shape_doc) THEN
    SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62022,MESSAGE_TEXT='620022: HIST source schema changed';
  END IF;
  IF EXISTS(SELECT 1 FROM information_schema.TRIGGERS WHERE EVENT_OBJECT_SCHEMA=db_name AND EVENT_OBJECT_TABLE=tab_name) THEN
    SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62029,MESSAGE_TEXT='620029: HIST apply with source triggers awaits dependency acceptance';
  END IF;
  SET @__sdp_hist_matches=NULL,@__sdp_hist_sql=CONCAT('SELECT COUNT(*) INTO @__sdp_hist_matches FROM ',
    sdp_hist.ident_sql(db_name),'.',sdp_hist.ident_sql(tab_name),' WHERE ',
    sdp_hist.image_predicate(IF(JSON_TYPE(expected_doc)='NULL',desired_doc,expected_doc),
      IF(JSON_TYPE(expected_doc)='NULL',keys_doc,NULL)),' FOR UPDATE');
  PREPARE __sdp_hist_source_check FROM @__sdp_hist_sql; SET prepared_flag=TRUE;
  EXECUTE __sdp_hist_source_check; DEALLOCATE PREPARE __sdp_hist_source_check; SET prepared_flag=FALSE;
  IF @__sdp_hist_matches<>IF(JSON_TYPE(expected_doc)='NULL',0,1) THEN
    SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62021,MESSAGE_TEXT='620021: HIST source row or key dependency changed';
  END IF;
  SET @__sdp_hist_sql=NULL,@__sdp_hist_matches=NULL;
END$$

DROP PROCEDURE IF EXISTS sdp_hist.preview$$
CREATE DEFINER='__sdp_hist_internal'@'localhost' PROCEDURE sdp_hist.preview(IN p_kind VARCHAR(16),IN p_revision VARCHAR(128),IN p_row_id VARCHAR(128))
SQL SECURITY INVOKER
BEGIN
  DECLARE actor_key VARCHAR(576) DEFAULT STARDATAPARADISE_ACTOR();
  DECLARE base CHAR(32); DECLARE target_sequence BIGINT UNSIGNED; DECLARE plan_key CHAR(32);
  DECLARE object_key VARCHAR(32); DECLARE stable_row CHAR(32); DECLARE finished BOOLEAN DEFAULT FALSE;
  DECLARE own_transaction BOOLEAN DEFAULT FALSE;
  DECLARE before_doc JSON; DECLARE after_doc JSON; DECLARE current_doc JSON; DECLARE desired_doc JSON;
  DECLARE key_doc JSON; DECLARE definition_doc JSON; DECLARE step_doc JSON; DECLARE columns_doc JSON;
  DECLARE changes_doc JSON DEFAULT JSON_ARRAY(); DECLARE conflicts_doc JSON DEFAULT JSON_ARRAY();
  DECLARE db_name VARCHAR(64); DECLARE tab_name VARCHAR(64); DECLARE engine_identity VARCHAR(32);
  DECLARE i INT; DECLARE k VARCHAR(64); DECLARE field_path TEXT; DECLARE conflict_found BOOLEAN; DECLARE plan_doc JSON;
  DECLARE targets CURSOR FOR SELECT c.object_id,c.row_id FROM sdp_hist.changes c JOIN sdp_hist.revisions r USING(revision)
    WHERE (p_kind='revert' AND c.revision=p_revision) OR (p_kind='restore' AND c.row_id=p_row_id AND r.sequence<=target_sequence)
    GROUP BY c.object_id,c.row_id ORDER BY MAX(r.sequence) DESC,MAX(c.ordinal) DESC;
  DECLARE CONTINUE HANDLER FOR NOT FOUND SET finished=TRUE;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN IF own_transaction THEN ROLLBACK; END IF; RESIGNAL; END;
  IF STARDATAPARADISE_TRANSACTION_ACTIVE()<>0 OR STARDATAPARADISE_TRANSACTION_DIRTY()<>0 OR @@autocommit<>1 THEN
    SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62020,MESSAGE_TEXT='620020: HIST preview/apply requires no open user transaction';
  END IF;
  IF p_kind NOT IN('revert','restore') THEN SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62010,MESSAGE_TEXT='620010: unsupported HIST preview kind'; END IF;
  IF p_revision IS NULL OR NOT REGEXP_LIKE(p_revision,'^[0-9a-f]{32}$','c') OR
     (p_kind='restore' AND (p_row_id IS NULL OR NOT REGEXP_LIKE(p_row_id,'^[0-9a-f]{32}$','c'))) THEN
    SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62015,MESSAGE_TEXT='620015: HIST ID expression must produce a 32 character UUID';
  END IF;
  SET target_sequence=(SELECT sequence FROM sdp_hist.revisions WHERE revision=p_revision);
  IF target_sequence IS NULL THEN SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62009,MESSAGE_TEXT='620009: HIST revision not found'; END IF;
  START TRANSACTION; SET own_transaction=TRUE;
  SELECT head INTO base FROM sdp_hist.branches WHERE name='main' FOR UPDATE;
  OPEN targets;
  target_loop: LOOP
    FETCH targets INTO object_key,stable_row;
    IF finished THEN LEAVE target_loop; END IF;
    SET conflict_found=FALSE;
    SET before_doc=(SELECT before_image FROM sdp_hist.changes WHERE revision=p_revision AND object_id=object_key AND row_id=stable_row ORDER BY ordinal LIMIT 1),
      after_doc=(SELECT c.after_image FROM sdp_hist.changes c JOIN sdp_hist.revisions r USING(revision) WHERE c.object_id=object_key AND c.row_id=stable_row AND r.sequence<=target_sequence ORDER BY r.sequence DESC,c.ordinal DESC LIMIT 1),
      current_doc=(SELECT c.after_image FROM sdp_hist.changes c JOIN sdp_hist.revisions r USING(revision) WHERE c.object_id=object_key AND c.row_id=stable_row ORDER BY r.sequence DESC,c.ordinal DESC LIMIT 1);
    SELECT c.schema_name,c.table_name,c.engine_id,c.key_columns,c.definition INTO db_name,tab_name,engine_identity,key_doc,definition_doc
      FROM sdp_hist.changes c JOIN sdp_hist.revisions r USING(revision) WHERE c.object_id=object_key AND c.row_id=stable_row AND r.sequence<=target_sequence ORDER BY r.sequence DESC,c.ordinal DESC LIMIT 1;
    IF p_kind='restore' THEN SET desired_doc=after_doc;
    ELSEIF before_doc IS NULL THEN
      SET desired_doc=NULL;
      IF NOT(current_doc<=>after_doc) THEN SET conflict_found=TRUE; END IF;
    ELSEIF after_doc IS NULL THEN
      SET desired_doc=before_doc;
      IF current_doc IS NOT NULL THEN SET conflict_found=TRUE; END IF;
    ELSEIF current_doc IS NULL THEN SET conflict_found=TRUE;
    ELSE
      SET desired_doc=current_doc,columns_doc=JSON_KEYS(before_doc),i=0;
      WHILE i<JSON_LENGTH(columns_doc) DO
        SET k=JSON_UNQUOTE(JSON_EXTRACT(columns_doc,CONCAT('$[',i,']'))),field_path=CONCAT('$.',JSON_QUOTE(k));
        IF NOT(JSON_EXTRACT(before_doc,field_path)<=>JSON_EXTRACT(after_doc,field_path)) THEN
          IF JSON_EXTRACT(current_doc,field_path)<=>JSON_EXTRACT(after_doc,field_path) THEN
            SET desired_doc=JSON_SET(desired_doc,field_path,JSON_EXTRACT(before_doc,field_path));
          ELSEIF NOT(JSON_EXTRACT(current_doc,field_path)<=>JSON_EXTRACT(before_doc,field_path)) THEN
            SET conflict_found=TRUE,conflicts_doc=JSON_ARRAY_APPEND(conflicts_doc,'$',JSON_OBJECT('row_id',stable_row,'field',k,'code','field_conflict'));
          END IF;
        END IF;
        SET i=i+1;
      END WHILE;
    END IF;
    IF conflict_found THEN
      SET conflicts_doc=JSON_ARRAY_APPEND(conflicts_doc,'$',JSON_OBJECT('row_id',stable_row,'code','row_conflict'));
    ELSEIF desired_doc IS NOT NULL AND EXISTS(SELECT 1 FROM sdp_hist.live_rows
        WHERE object_id=object_key AND key_hash=sdp_hist.key_hash(desired_doc,key_doc) AND row_id<>stable_row) THEN
      SET conflicts_doc=JSON_ARRAY_APPEND(conflicts_doc,'$',JSON_OBJECT('row_id',stable_row,'code','row_identity_conflict'));
    ELSEIF NOT(current_doc<=>desired_doc) THEN
      SET step_doc=JSON_OBJECT('schema',db_name,'table',tab_name,'object_id',object_key,'engine_id',engine_identity,'row_id',stable_row,
        'key_columns',key_doc,'definition',definition_doc,'source_fingerprint',sdp_hist.source_fingerprint(db_name,tab_name),
        'expected',current_doc,'desired',desired_doc,'operation',IF(current_doc IS NULL,'insert',IF(desired_doc IS NULL,'delete','update')));
      CALL sdp_hist.check_source(step_doc);
      SET step_doc=JSON_SET(step_doc,'$.sql',sdp_hist.step_sql(step_doc)),changes_doc=JSON_ARRAY_APPEND(changes_doc,'$',step_doc);
    END IF;
  END LOOP;
  CLOSE targets;
  IF JSON_LENGTH(changes_doc)=0 AND JSON_LENGTH(conflicts_doc)=0 THEN
    SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62028,MESSAGE_TEXT='620028: HIST target produces no source changes';
  END IF;
  SET plan_key=REPLACE(UUID(),'-',''),plan_doc=JSON_OBJECT('plan_id',plan_key,'kind',p_kind,'target_revision',p_revision,'branch','main',
    'base_revision',base,'changes',changes_doc,'conflicts',conflicts_doc,'expires_at',TIMESTAMPADD(MINUTE,10,CURRENT_TIMESTAMP(6)),
    'validation','source object/schema/row checked; native constraints checked again during apply');
  INSERT INTO sdp_hist.plans(plan_id,actor,kind,target_revision,base_revision,document,document_hash,expires_at)
    VALUES(plan_key,actor_key,p_kind,p_revision,base,plan_doc,SHA2(CAST(plan_doc AS CHAR),256),TIMESTAMPADD(MINUTE,10,CURRENT_TIMESTAMP(6)));
  COMMIT; SET own_transaction=FALSE;
  SELECT plan_doc AS hist;
END$$

DROP PROCEDURE IF EXISTS sdp_hist.apply_plan$$
CREATE DEFINER='__sdp_hist_internal'@'localhost' PROCEDURE sdp_hist.apply_plan(IN p_plan VARCHAR(128),IN p_message LONGTEXT)
SQL SECURITY INVOKER
BEGIN
  DECLARE actor_key VARCHAR(576) DEFAULT STARDATAPARADISE_ACTOR();
  DECLARE plan_owner VARCHAR(576); DECLARE plan_doc JSON; DECLARE plan_hash CHAR(64); DECLARE plan_expiry TIMESTAMP(6);
  DECLARE expected_head CHAR(32); DECLARE actual_head CHAR(32); DECLARE receipt_doc JSON;
  DECLARE i INT DEFAULT 0; DECLARE step_doc JSON; DECLARE post_step JSON; DECLARE prepared_flag BOOLEAN DEFAULT FALSE;
  DECLARE affected_rows BIGINT;
  DECLARE own_transaction BOOLEAN DEFAULT FALSE;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN
    IF prepared_flag THEN DEALLOCATE PREPARE __sdp_hist_apply_step; END IF;
    SET @__sdp_hist_sql=NULL; IF own_transaction THEN ROLLBACK; END IF; RESIGNAL;
  END;
  IF STARDATAPARADISE_TRANSACTION_ACTIVE()<>0 OR STARDATAPARADISE_TRANSACTION_DIRTY()<>0 OR @@autocommit<>1 THEN
    SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62020,MESSAGE_TEXT='620020: HIST preview/apply requires no open user transaction';
  END IF;
  IF p_plan IS NULL OR NOT REGEXP_LIKE(p_plan,'^[0-9a-f]{32}$','c') THEN
    SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62015,MESSAGE_TEXT='620015: HIST ID expression must produce a 32 character UUID';
  END IF;
  IF CHAR_LENGTH(COALESCE(p_message,''))>512 THEN
    SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62046,MESSAGE_TEXT='620046: HIST apply message exceeds 512 characters';
  END IF;
  IF NOT EXISTS(SELECT 1 FROM performance_schema.global_variables WHERE VARIABLE_NAME='sdp_hist_sql' AND VARIABLE_VALUE='ON') THEN
    SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62031,MESSAGE_TEXT='620031: HIST apply requires enabled native capture';
  END IF;
  START TRANSACTION; SET own_transaction=TRUE;
  SELECT actor,document,document_hash,expires_at,base_revision INTO plan_owner,plan_doc,plan_hash,plan_expiry,expected_head
    FROM sdp_hist.plans WHERE plan_id=p_plan FOR UPDATE;
  IF plan_owner IS NULL OR BINARY plan_owner<>BINARY actor_key THEN
    SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62023,MESSAGE_TEXT='620023: HIST plan is absent or belongs to another actor';
  END IF;
  SET receipt_doc=(SELECT result FROM sdp_hist.receipts WHERE plan_id=p_plan AND actor=actor_key);
  IF receipt_doc IS NOT NULL THEN
    COMMIT; SET own_transaction=FALSE;
    SELECT JSON_SET(receipt_doc,'$.replayed',TRUE) AS hist;
  ELSE
    IF CURRENT_TIMESTAMP(6)>plan_expiry OR SHA2(CAST(plan_doc AS CHAR),256)<>plan_hash THEN
      SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62021,MESSAGE_TEXT='620021: HIST plan expired or changed';
    END IF;
    IF JSON_LENGTH(JSON_EXTRACT(plan_doc,'$.conflicts'))<>0 OR JSON_LENGTH(JSON_EXTRACT(plan_doc,'$.changes'))=0 THEN
      SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62024,MESSAGE_TEXT='620024: HIST plan has conflicts or no changes';
    END IF;
    SELECT head INTO actual_head FROM sdp_hist.branches WHERE name='main' FOR UPDATE;
    IF NOT(actual_head<=>expected_head) THEN SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62021,MESSAGE_TEXT='620021: HIST preview base revision is stale'; END IF;
    WHILE i<JSON_LENGTH(JSON_EXTRACT(plan_doc,'$.changes')) DO
      SET step_doc=JSON_EXTRACT(plan_doc,CONCAT('$.changes[',i,']'));
      CALL sdp_hist.check_source(step_doc);
      SET @__sdp_hist_sql=sdp_hist.step_sql(step_doc);
      PREPARE __sdp_hist_apply_step FROM @__sdp_hist_sql; SET prepared_flag=TRUE;
      EXECUTE __sdp_hist_apply_step; SET affected_rows=ROW_COUNT();
      DEALLOCATE PREPARE __sdp_hist_apply_step; SET prepared_flag=FALSE;
      IF affected_rows<>1 THEN SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62030,MESSAGE_TEXT='620030: HIST step did not change exactly one source row'; END IF;
      SET post_step=JSON_SET(step_doc,'$.expected',JSON_EXTRACT(step_doc,'$.desired'),
        '$.desired',IF(JSON_TYPE(JSON_EXTRACT(step_doc,'$.desired'))='NULL',JSON_EXTRACT(step_doc,'$.expected'),JSON_EXTRACT(step_doc,'$.desired')));
      CALL sdp_hist.check_source(post_step);
      SET @__sdp_hist_sql=NULL,i=i+1;
    END WHILE;
    INSERT INTO sdp_hist.receipts(plan_id,actor,connection_id,message) VALUES(p_plan,actor_key,CONNECTION_ID(),COALESCE(p_message,''));
    COMMIT; SET own_transaction=FALSE;
    SET receipt_doc=(SELECT result FROM sdp_hist.receipts WHERE plan_id=p_plan AND actor=actor_key);
    IF receipt_doc IS NULL THEN SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62030,MESSAGE_TEXT='620030: native HIST publication did not finalize receipt'; END IF;
    SELECT receipt_doc AS hist;
  END IF;
END$$
DELIMITER ;

-- BEGIN HIST MANAGED GRANT RESTORE
CALL mysql.__sdp_hist_plans_restore_grants_v1();
DROP PROCEDURE mysql.__sdp_hist_plans_restore_grants_v1;
DROP TEMPORARY TABLE sdp_hist.__saved_plans_routine_grants_v1;
SET @__hist_restore_grant=NULL;
-- END HIST MANAGED GRANT RESTORE
