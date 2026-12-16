-- Run this file as the PostgreSQL superuser against the postgres database.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hw1_user') THEN
        CREATE ROLE hw1_user LOGIN PASSWORD 'CHANGE_ME';
    ELSE
        ALTER ROLE hw1_user WITH LOGIN PASSWORD 'CHANGE_ME';
    END IF;
END
$$;

SELECT 'CREATE DATABASE hw1 OWNER hw1_user'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'hw1')\gexec

ALTER DATABASE hw1 OWNER TO hw1_user;
