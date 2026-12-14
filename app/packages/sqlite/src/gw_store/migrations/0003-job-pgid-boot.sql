-- Record the host boot with each job's process group id (contract 0301, table jobs, column pgid_boot).
-- A pgid is only meaningful during the boot that recorded it: after a reboot the number can name an
-- unrelated process group, so the store never signals a group whose boot id differs or is unknown.
-- Rows recorded before this migration keep pgid_boot NULL (unknown boot).

ALTER TABLE jobs ADD COLUMN pgid_boot TEXT;
