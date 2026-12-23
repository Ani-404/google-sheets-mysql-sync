-- Run once in a new, empty MySQL 8.4 database.
CREATE TABLE users (
  __id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
  name VARCHAR(200) NOT NULL DEFAULT '',
  email VARCHAR(200) NOT NULL DEFAULT '',
  role VARCHAR(100) NOT NULL DEFAULT '',
  __version INT UNSIGNED NOT NULL DEFAULT 1,
  __last_modified_utc TIMESTAMP(6) DEFAULT CURRENT_TIMESTAMP(6)
    ON UPDATE CURRENT_TIMESTAMP(6)
) ENGINE=InnoDB;

-- A notification is a request to refresh one ID from its latest committed state.
CREATE TABLE change_log (
  id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  user_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  op ENUM('INSERT','UPDATE','DELETE') NOT NULL,
  source ENUM('db','sheet') NOT NULL DEFAULT 'db',
  created_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  processed_at TIMESTAMP(6) NULL,
  attempts INT UNSIGNED NOT NULL DEFAULT 0,
  retry_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  last_error VARCHAR(100) NULL,
  INDEX ready (processed_at, retry_at, id),
  INDEX per_user (user_id, processed_at, id)
) ENGINE=InnoDB;

CREATE TABLE sheet_receipts (
  event_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
  fingerprint CHAR(64) NOT NULL,
  version INT UNSIGNED NOT NULL,
  created_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
) ENGINE=InnoDB;

DELIMITER //
CREATE TRIGGER users_version_insert BEFORE INSERT ON users
FOR EACH ROW
BEGIN
  IF NOT IS_UUID(NEW.__id) OR CHAR_LENGTH(NEW.__id) <> 36 OR NEW.__id <> LOWER(NEW.__id) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Use a lowercase UUID for __id';
  END IF;
  IF EXISTS (SELECT 1 FROM change_log WHERE user_id = NEW.__id AND op = 'DELETE') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Deleted IDs cannot be reused';
  END IF;
  SET NEW.__version = 1;
END//

CREATE TRIGGER users_version_update BEFORE UPDATE ON users
FOR EACH ROW
BEGIN
  IF NEW.__id <> OLD.__id THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'User IDs are immutable';
  END IF;
  SET NEW.__version = OLD.__version + 1;
END//
DELIMITER ;

CREATE TRIGGER users_insert AFTER INSERT ON users
FOR EACH ROW INSERT INTO change_log (user_id, op) VALUES (NEW.__id, 'INSERT');

CREATE TRIGGER users_update AFTER UPDATE ON users
FOR EACH ROW INSERT INTO change_log (user_id, op) VALUES (NEW.__id, 'UPDATE');

CREATE TRIGGER users_delete AFTER DELETE ON users
FOR EACH ROW INSERT INTO change_log (user_id, op) VALUES (OLD.__id, 'DELETE');
