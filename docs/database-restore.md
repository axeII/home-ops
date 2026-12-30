# Restore a database

`postgres-backup` in the `database` namespace dumps every database listed in its `POSTGRES_DB` each night
at 23:00. The dumps are on the NAS in `/mnt/storage0/pgbackup`, in `last`, `daily`, `weekly` and `monthly`.
They are plain SQL, so they need `psql` and not `pg_restore`.

Start a pod with the dumps and the Postgres superuser:

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: pg-restore
  namespace: database
spec:
  restartPolicy: Never
  automountServiceAccountToken: false
  securityContext:
    runAsUser: 1000
    runAsGroup: 1000
  containers:
    - name: shell
      image: mirror.gcr.io/prodrigestivill/postgres-backup-local:17
      command: ["sleep", "infinity"]
      env:
        - name: PGHOST
          value: db.internal
        - name: PGUSER
          value: postgres
        - name: PGPASSWORD
          valueFrom:
            secretKeyRef:
              name: pgbackup-secret
              key: POSTGRES_PASSWORD
      volumeMounts:
        - name: backups
          mountPath: /backups
          readOnly: true
  volumes:
    - name: backups
      nfs:
        server: nas.internal
        path: /mnt/storage0/pgbackup
        readOnly: true
```

Restore into a second database first, which leaves the live one alone. In
`kubectl exec -it -n database pg-restore -- bash`:

```bash
DB=website
DUMP=/backups/last/$DB-latest.sql.gz
OWNER=$(psql -Atc "select pg_get_userbyid(datdba) from pg_database where datname = '$DB'")
psql -c "create database ${DB}_restore owner $OWNER"
gunzip -c $DUMP | tail -n 5 | grep "dump complete" &&
  gunzip -c $DUMP | psql -v ON_ERROR_STOP=1 --single-transaction -q -d ${DB}_restore
```

Nothing is restored unless it prints `PostgreSQL database dump complete`, because a dump that was cut off
has no such line. Take an older one from `daily` then.

If the database is gone, `OWNER` is empty. Let the app's `postgres-init` create the user and an empty
database first: restart the app, or for `website` delete the Job `website-db` and let Flux run it again.

Look at the result in `${DB}_restore`. To use it, stop the app, close every session and swap the two:

```bash
psql -c "select pg_terminate_backend(pid) from pg_stat_activity where datname in ('$DB', '${DB}_restore')"
psql -v ON_ERROR_STOP=1 --single-transaction -c "alter database $DB rename to ${DB}_old" -c "alter database ${DB}_restore rename to $DB"
```

Start the app, and once it works, drop `${DB}_old` and delete the pod.
