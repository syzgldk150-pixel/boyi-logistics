-- The legacy rows stay together, even if a new standard book is required.
CREATE TABLE {{finance_db}}.finance_books (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 company VARCHAR(150) NOT NULL, name VARCHAR(150) NOT NULL UNIQUE,
 credit_code VARCHAR(32) NOT NULL DEFAULT '', remark VARCHAR(500) NOT NULL DEFAULT '',
 archived BOOLEAN NOT NULL DEFAULT FALSE, revision INT NOT NULL DEFAULT 1,
 created_by VARCHAR(128) NOT NULL, created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
INSERT INTO {{finance_db}}.finance_books(id,company,name,created_by) VALUES(1,'博益物流','博益物流','migration_116');
CREATE TABLE {{finance_db}}.finance_book_members (
 book_id BIGINT UNSIGNED NOT NULL, user_id BIGINT UNSIGNED NOT NULL,
 role_code ENUM('accountant','cashier','clerk','reader') NOT NULL,
 can_assign BOOLEAN NOT NULL DEFAULT FALSE, can_payroll BOOLEAN NOT NULL DEFAULT FALSE,
 PRIMARY KEY(book_id,user_id), FOREIGN KEY(book_id) REFERENCES {{finance_db}}.finance_books(id)
) ENGINE=InnoDB;
CREATE TABLE {{finance_db}}.finance_book_archives (
 book_id BIGINT UNSIGNED PRIMARY KEY, summary JSON NOT NULL, archived_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6),
 FOREIGN KEY(book_id) REFERENCES {{finance_db}}.finance_books(id)
) ENGINE=InnoDB;
CREATE TABLE {{finance_db}}.finance_book_defaults (
 position_no INT PRIMARY KEY, entity VARCHAR(72) NOT NULL, seed JSON NOT NULL
) ENGINE=InnoDB;
CREATE TABLE {{finance_db}}.finance_book_actions (
 request_id CHAR(36) PRIMARY KEY, actor_id VARCHAR(128) NOT NULL, operation VARCHAR(48) NOT NULL,
 digest CHAR(64) NOT NULL, result JSON NOT NULL, created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6)
) ENGINE=InnoDB;
