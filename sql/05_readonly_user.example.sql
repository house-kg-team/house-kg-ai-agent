-- Read-only user for the AI agent: can only SELECT (and run procedures), nothing else.
-- Replace CHANGE_ME with your own password and put the same one in .env (MYSQL_RO_PASSWORD). Do not commit a real password.
CREATE USER IF NOT EXISTS 'house_reader'@'localhost' IDENTIFIED BY 'CHANGE_ME';
GRANT SELECT, EXECUTE ON house_kg.* TO 'house_reader'@'localhost';
FLUSH PRIVILEGES;
