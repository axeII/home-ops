# Off-site app backups (Eunomia)

Apps back up to the NAS every night through `kubernetes/components/volsync`. Apps that also include
`kubernetes/components/volsync-eunomia` send a second backup straight to Eunomia over SFTP, Saturday
at 03:00 UTC. It is a separate Kopia repository, so it doesn't need the NAS to run and damage to the
NAS repository can't spread to it. It keeps 8 weekly and 6 monthly snapshots. A Kopia maintenance job
on Saturday at 06:00 UTC frees the space of expired ones.

To add an app, list the component next to `volsync` in its `ks.yaml`:

```yaml
components:
  - ../../../../components/volsync
  - ../../../../components/volsync-eunomia
```

## Credentials

Both repositories use `KOPIA_PASSWORD` from the 1Password item `kopia`. The SSH key is the field
`EUNOMIA_SSH_KEY_B64` in the same item: the private key file, base64-encoded on one line, because
1Password text fields drop line breaks.

Every app with the component gets its own copy of that key and password, so anyone who can read those
Secrets can also delete the off-site backups. The copy protects against losing the NAS or the
cluster, not against someone who has broken into the cluster.

## Server side

Eunomia's setup is not managed from this repo. The user `kopia` can only use SFTP and only sees
`/data/kopia`:

- `/data/kopia` belongs to root, which `ChrootDirectory` requires. `/data/kopia/repository` belongs
  to `kopia`, mode 700.
- The public key is in `/etc/ssh/authorized_keys.d/kopia`.
- The restrictions are in `/etc/ssh/sshd_config.d/10-kopia-sftp.conf`.

If the server's host keys change, update `SFTP_KNOWN_HOSTS_DATA` in the component and in
`kubernetes/apps/volsync-system/volsync/maintenance/eunomia-externalsecret.yaml`. List every key
type, because Kopia fails with `knownhosts: key mismatch` when only one is there.

## Restore

This restores the latest off-site backup of `bazarr` into a new volume and leaves the app alone.
Keep `eunomia` in the name: the admission policy that mounts the NAS into backup jobs skips jobs
named that way.

```yaml
apiVersion: volsync.backube/v1alpha1
kind: ReplicationDestination
metadata:
  name: bazarr-eunomia-restore
  namespace: media
spec:
  trigger:
    manual: restore-once
  kopia:
    repository: bazarr-eunomia-secret
    sourceIdentity:
      sourceName: bazarr-eunomia
    accessModes: [ReadWriteOnce]
    capacity: 2Gi
    copyMethod: Direct
    storageClassName: ceph-block
    moverSecurityContext:
      runAsUser: 1000
      runAsGroup: 1000
      fsGroup: 1000
```
