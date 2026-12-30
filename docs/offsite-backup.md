# Off-site app backups (Eunomia)

Every app with `kubernetes/components/volsync` backs up twice: to the NAS every night, and straight to
Eunomia over SFTP on Saturday from 03:00 UTC. The second one comes from
`kubernetes/components/volsync-eunomia`, which the first includes. It is a separate Kopia repository,
so it doesn't need the NAS to run and damage to the NAS repository can't spread to it. It keeps 8
weekly and 6 monthly snapshots. A Kopia maintenance job on Saturday at 06:00 UTC frees the space of
expired ones.

A new app needs one extra value in its `ks.yaml`, the minute after 03:00 UTC when it starts. Pick one
that no other app uses, because Eunomia drops SSH connections when too many open at once:

```yaml
postBuild:
  substitute:
    APP: *app
    VOLSYNC_EUNOMIA_MINUTE: "54"
```

The first backup starts as soon as the app is added, whatever the schedule says. It can sit on
`Secret not found` for up to 17 minutes, because it is created moments before its Secret.

## Removed apps

Removing an app deletes its volume but keeps the snapshots it already has, because Kopia only applies
retention to an app when that app backs up again. Plex, removed in December 2026, has snapshots in
both repositories. Overseerr, Tautulli and Libre Closet were removed before the off-site backups
started, so theirs are only on the NAS.

To bring an app back, revert the PR that removed it. Its volume is then filled from the newest NAS
snapshot.

## Credentials

Both repositories use `KOPIA_PASSWORD` from the 1Password item `kopia`. The SSH key is the field
`EUNOMIA_SSH_KEY_B64` in the same item: the private key file, base64-encoded on one line, because
1Password text fields drop line breaks.

The Secrets refresh once a day to save 1Password requests, which are limited to 1,000 a day on
personal and family plans. To pick up a changed value sooner, force a refresh per app:

```sh
kubectl -n media annotate externalsecret bazarr-volsync bazarr-eunomia force-sync=$(date +%s) --overwrite
```

Every app gets its own copy of that key and password, so anyone who can read those Secrets can also
delete the off-site backups. The copy protects against losing the NAS or the cluster, not against
someone who has broken into the cluster.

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

The restored files are in the claim `volsync-bazarr-eunomia-restore-dest`, which is deleted together
with the `ReplicationDestination`.

In a namespace whose network policy limits outgoing traffic, the restore job also needs a rule for
Eunomia. `kubernetes/apps/website/photos/app/networkpolicy.yaml` allows it for the name
`photos-eunomia-restore` and no other. That volume is on CephFS, so its restore uses:

```yaml
    accessModes: [ReadWriteMany]
    capacity: 10Gi
    storageClassName: ceph-filesystem
    cacheAccessModes: [ReadWriteOnce]
    cacheCapacity: 2Gi
    cacheStorageClassName: ceph-block
```
