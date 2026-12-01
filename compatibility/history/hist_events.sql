-- Durable commit-event polling and immutable revision tags. No live row images.
-- BEGIN HIST MANAGED GRANT SNAPSHOT
-- Run on a dedicated administrator connection and stop on the first error.
-- A component namespace author cannot replace this mysql-schema helper.
SET @__hist_grants_helper_ok=NOT EXISTS(SELECT 1 FROM information_schema.ROUTINES
  WHERE ROUTINE_SCHEMA='mysql' AND ROUTINE_NAME='__sdp_hist_events_restore_grants_v1'
    AND (ROUTINE_TYPE<>'PROCEDURE' OR DEFINER<>'__sdp_hist_internal@localhost' OR SECURITY_TYPE<>'INVOKER'));
SET @__hist_grants_assert=IF(@__hist_grants_helper_ok,'DO 0',
  'SELECT * FROM information_schema.HIST_ROUTINE_RESTORE_HELPER_COLLISION');
PREPARE __hist_grants_check FROM @__hist_grants_assert;
EXECUTE __hist_grants_check;
DEALLOCATE PREPARE __hist_grants_check;
CREATE TEMPORARY TABLE sdp_hist.__saved_events_routine_grants_v1 AS
  SELECT p.User,p.Host,p.Routine_name,p.Routine_type,CAST(p.Proc_priv AS CHAR(128)) privileges,
    SHA2(CAST(JSON_OBJECT('plugin',u.plugin,'authentication_string',u.authentication_string,'locked',u.account_locked,'attributes',u.User_attributes) AS CHAR),256) account_fingerprint
  FROM mysql.procs_priv p JOIN mysql.user u ON BINARY u.User=BINARY p.User AND BINARY u.Host=BINARY p.Host
  WHERE p.Db='sdp_hist' AND ((Routine_type='PROCEDURE' AND Routine_name='poll_events') OR (Routine_type='PROCEDURE' AND Routine_name='ack_events') OR (Routine_type='PROCEDURE' AND Routine_name='create_tag'))
    AND NOT(BINARY p.User=BINARY '__sdp_hist_internal' AND BINARY p.Host=BINARY 'localhost');
DELIMITER $$
DROP PROCEDURE IF EXISTS mysql.__sdp_hist_events_restore_grants_v1$$
CREATE DEFINER='__sdp_hist_internal'@'localhost' PROCEDURE mysql.__sdp_hist_events_restore_grants_v1()
SQL SECURITY INVOKER
BEGIN
  DECLARE user_value VARCHAR(128); DECLARE host_value VARCHAR(1024); DECLARE routine_value VARCHAR(64);
  DECLARE type_value VARCHAR(16); DECLARE privileges_value VARCHAR(128); DECLARE grant_value VARCHAR(128);
  DECLARE account_hash CHAR(64); DECLARE done BOOLEAN DEFAULT FALSE;
  DECLARE saved_grants CURSOR FOR SELECT User,Host,Routine_name,Routine_type,privileges,account_fingerprint FROM sdp_hist.__saved_events_routine_grants_v1;
  DECLARE CONTINUE HANDLER FOR NOT FOUND SET done=TRUE;
  OPEN saved_grants;
  grant_loop: LOOP
    FETCH saved_grants INTO user_value,host_value,routine_value,type_value,privileges_value,account_hash;
    IF done THEN LEAVE grant_loop; END IF;
    IF NOT((type_value='PROCEDURE' AND routine_value='poll_events') OR (type_value='PROCEDURE' AND routine_value='ack_events') OR (type_value='PROCEDURE' AND routine_value='create_tag')) OR NOT(account_hash<=>(SELECT SHA2(CAST(JSON_OBJECT('plugin',u.plugin,'authentication_string',u.authentication_string,'locked',u.account_locked,'attributes',u.User_attributes) AS CHAR),256) FROM mysql.user u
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
DROP PROCEDURE IF EXISTS sdp_hist.poll_events$$
CREATE DEFINER='__sdp_hist_internal'@'localhost' PROCEDURE sdp_hist.poll_events(IN p_consumer VARCHAR(128),IN p_limit INT)
SQL SECURITY INVOKER
BEGIN
  DECLARE actor_key VARCHAR(576) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT STARDATAPARADISE_ACTOR();
  DECLARE checkpoint BIGINT UNSIGNED; DECLARE last_position BIGINT UNSIGNED;
  DECLARE events_doc JSON; DECLARE own_transaction BOOLEAN DEFAULT FALSE;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN IF own_transaction THEN ROLLBACK; END IF; RESIGNAL; END;
  IF STARDATAPARADISE_TRANSACTION_ACTIVE()<>0 OR STARDATAPARADISE_TRANSACTION_DIRTY()<>0 OR @@autocommit<>1 THEN
    SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62020,MESSAGE_TEXT='620020: HIST event consumer command requires no open transaction';
  END IF;
  IF p_consumer IS NULL OR p_consumer='' THEN SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62041,MESSAGE_TEXT='620041: HIST consumer name is required'; END IF;
  SET p_limit=LEAST(GREATEST(COALESCE(p_limit,100),1),500);
  START TRANSACTION; SET own_transaction=TRUE;
  INSERT IGNORE INTO sdp_hist.consumers(actor,consumer) VALUES(actor_key,p_consumer);
  SELECT acked_position INTO checkpoint FROM sdp_hist.consumers WHERE actor=actor_key AND consumer=p_consumer FOR UPDATE;
  SELECT COALESCE(JSON_ARRAYAGG(p.document),JSON_ARRAY()),MAX(p.position) INTO events_doc,last_position FROM (
    SELECT position,JSON_OBJECT('position',position,'event_id',event_id,'branch',branch,'revision',revision,
      'kind',kind,'target_revision',target_revision,'objects',objects,'object_count',object_count,
      'objects_truncated',object_count>64,'observed_at',observed_at) document
    FROM sdp_hist.events WHERE position>checkpoint ORDER BY position LIMIT p_limit
  ) p;
  SET last_position=COALESCE(last_position,checkpoint);
  UPDATE sdp_hist.consumers SET sent_position=GREATEST(sent_position,last_position) WHERE actor=actor_key AND consumer=p_consumer;
  COMMIT; SET own_transaction=FALSE;
  SELECT JSON_OBJECT('consumer',p_consumer,'acked_position',checkpoint,'next_position',last_position,'events',events_doc,
    'delivery','at_least_once','retention','unpruned','images_included',FALSE) AS hist;
END$$

DROP PROCEDURE IF EXISTS sdp_hist.ack_events$$
CREATE DEFINER='__sdp_hist_internal'@'localhost' PROCEDURE sdp_hist.ack_events(IN p_consumer VARCHAR(128),IN p_position BIGINT UNSIGNED)
SQL SECURITY INVOKER
BEGIN
  DECLARE actor_key VARCHAR(576) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT STARDATAPARADISE_ACTOR();
  DECLARE acknowledged BIGINT UNSIGNED; DECLARE sent BIGINT UNSIGNED;
  DECLARE own_transaction BOOLEAN DEFAULT FALSE;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN IF own_transaction THEN ROLLBACK; END IF; RESIGNAL; END;
  IF STARDATAPARADISE_TRANSACTION_ACTIVE()<>0 OR STARDATAPARADISE_TRANSACTION_DIRTY()<>0 OR @@autocommit<>1 THEN
    SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62020,MESSAGE_TEXT='620020: HIST event consumer command requires no open transaction';
  END IF;
  START TRANSACTION; SET own_transaction=TRUE;
  SELECT acked_position,sent_position INTO acknowledged,sent FROM sdp_hist.consumers WHERE actor=actor_key AND consumer=p_consumer FOR UPDATE;
  IF sent IS NULL OR p_position IS NULL OR p_position>sent OR p_position<acknowledged THEN
    SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62042,MESSAGE_TEXT='620042: HIST ACK is outside the delivered cursor range';
  END IF;
  UPDATE sdp_hist.consumers SET acked_position=p_position WHERE actor=actor_key AND consumer=p_consumer;
  COMMIT; SET own_transaction=FALSE;
  SELECT JSON_OBJECT('consumer',p_consumer,'acked_position',p_position) AS hist;
END$$

DROP PROCEDURE IF EXISTS sdp_hist.create_tag$$
CREATE DEFINER='__sdp_hist_internal'@'localhost' PROCEDURE sdp_hist.create_tag(IN p_name VARCHAR(128),IN p_revision CHAR(32))
SQL SECURITY INVOKER
BEGIN
  DECLARE actor_key VARCHAR(576) DEFAULT STARDATAPARADISE_ACTOR();
  DECLARE existing_revision CHAR(32); DECLARE own_transaction BOOLEAN DEFAULT FALSE;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN IF own_transaction THEN ROLLBACK; END IF; RESIGNAL; END;
  IF STARDATAPARADISE_TRANSACTION_ACTIVE()<>0 OR STARDATAPARADISE_TRANSACTION_DIRTY()<>0 OR @@autocommit<>1 THEN
    SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62020,MESSAGE_TEXT='620020: HIST tag requires no open transaction';
  END IF;
  IF p_name IS NULL OR p_name='' OR NOT EXISTS(SELECT 1 FROM sdp_hist.revisions WHERE revision=p_revision) THEN
    SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62043,MESSAGE_TEXT='620043: HIST tag name or revision is invalid';
  END IF;
  START TRANSACTION; SET own_transaction=TRUE;
  INSERT IGNORE INTO sdp_hist.tags VALUES(p_name,p_revision,actor_key,CURRENT_TIMESTAMP(6));
  SELECT revision INTO existing_revision FROM sdp_hist.tags WHERE name=p_name FOR UPDATE;
  IF existing_revision<>p_revision THEN
    SIGNAL SQLSTATE '45000' SET MYSQL_ERRNO=62044,MESSAGE_TEXT='620044: HIST immutable tag already targets another revision';
  END IF;
  COMMIT; SET own_transaction=FALSE;
  SELECT JSON_OBJECT('tag',p_name,'revision',p_revision,'immutable',TRUE) AS hist;
END$$
DELIMITER ;

-- BEGIN HIST MANAGED GRANT RESTORE
CALL mysql.__sdp_hist_events_restore_grants_v1();
DROP PROCEDURE mysql.__sdp_hist_events_restore_grants_v1;
DROP TEMPORARY TABLE sdp_hist.__saved_events_routine_grants_v1;
SET @__hist_restore_grant=NULL;
-- END HIST MANAGED GRANT RESTORE
