# Manual VolSync Snapshot Restore Guide

<!-- **Path:** `kubernetes/components/volsync/MANUAL_RESTORE.md` -->

> **Prefer automated restore for most cases:**
> ```bash
> just volsync-restore <app> <namespace>
> ```
> Use this manual guide **only** when you need to restore a *specific* snapshot ID (point-in-time recovery beyond the latest snapshot).

## A volume without an app of the same name

`just volsync-restore` scales the app with the name of the volume. `photos` in `website` belongs to `api`,
so restore its latest snapshot by hand. Everything written since the last backup is lost.

Get the files first:

```bash
export APP=photos NS=website
flux suspend kustomization $APP -n $NS
T=$(date +%s)
kubectl patch replicationdestination $APP-dst -n $NS --type merge -p "{\"spec\":{\"trigger\":{\"manual\":\"$T\"}}}"
kubectl wait replicationdestination $APP-dst -n $NS --for=jsonpath='{.status.lastManualSync}'=$T --timeout=30m
kubectl get replicationdestination $APP-dst -n $NS -o jsonpath='{.status.latestMoverStatus.logs}{"\n"}'
```

Only go on if the last line says `Snapshot restore completed successfully`. The result `Successful` is not
enough, because VolSync also reports it when it found no backup and restored nothing. If the wait times out,
read `kubectl logs -n $NS job/volsync-dst-$APP-dst`, and resume the Kustomization to leave everything as it was.

Then stop `api`, or the claim is never deleted. Deleting it deletes the old files, and Flux creates it again
from the restored ones:

```bash
flux suspend kustomization website -n $NS
kubectl scale deployment api-primary -n $NS --replicas=0
kubectl delete pvc $APP -n $NS
flux resume kustomization $APP -n $NS
kubectl scale deployment api-primary -n $NS --replicas=1
flux resume kustomization website -n $NS
```

Kubernetes gives the group write access to the files, everything else about them is the same as before.

## A specific snapshot

Use this procedure to restore a **specific** snapshot ID (found via Kopia UI) when the automated `just volsync-restore` cannot be used (e.g., needed specific point-in-time recovery).

## 1. Set Variables

Define the target application and environment details.

```bash
# === CONFIGURATION ===
export APP=seerr                          # Deployment / PVC name
export NS=media                           # Namespace
export NFS_SERVER=nas.internal            # TrueNAS hostname or IP
export NFS_PATH=/mnt/storage0/backup      # Kopia repo parent folder (NFS share)
export UID=1000                           # File ownership UID (1000 for most apps, 999 for Postgres)
```

## 2. Stop the World
```bash
flux suspend kustomization $APP -n $NS
flux suspend helmrelease $APP -n $NS
kubectl scale deployment $APP -n $NS --replicas=0
```

## 3. Deploy Restore Shell

```bash
cat <<EOF > restore-shell.yaml
apiVersion: v1
kind: Pod
metadata:
  name: ${APP}-restore-shell
  namespace: ${NS}
spec:
  restartPolicy: Never
  containers:
    - name: shell
      image: kopia/kopia:latest
      # Sleep forever so we can log in
      command: ["/bin/bash", "-c", "sleep infinity"]
      env:
        - name: KOPIA_PASSWORD
          valueFrom:
            secretKeyRef:
              name: ${APP}-volsync-secret
              key: KOPIA_PASSWORD
      volumeMounts:
        - name: data
          mountPath: /data
        - name: repository
          mountPath: /repository
  volumes:
    - name: data
      persistentVolumeClaim:
        claimName: ${APP}
    - name: repository
      nfs:
        server: ${NFS_SERVER}
        path: ${NFS_PATH}
EOF

kubectl apply -f restore-shell.yaml
kubectl wait --for=condition=ready pod/${APP}-restore-shell -n $NS --timeout=60s
```

---
## 4. Execute Restore

```bash
kubectl exec -it ${APP}-restore-shell -n $NS -- bash
```

### Inside the Pod (Run these commands):

```bash
# 1. Connect to the Repo
# Note: Hostname/Username usually match the App name in VolSync setup
kopia repository connect filesystem --path=/repository --override-hostname=${APP} --override-username=${APP}

# 2. (Optional) Verify Snapshots
kopia snapshot list

# 3. Wipe Bad Data (Recommended for clean restore)
# ⚠️ WARNING: This deletes current PVC data
rm -rf /data/*

# 4. Restore Specific Snapshot
# Go to your Kopia UI (e.g. kopia.dcunha.io) to find the Snapshot ID (e.g. k3eda...)
kopia snapshot restore <SNAPSHOT_ID> /data

# 5. Fix Permissions
# Restore often leaves files as root. Reset to the app's user ID.
chown -R ${UID}:${UID} /data

exit
```

## 5. Cleanup & Resume

```bash
# Delete Shell
kubectl delete -f restore-shell.yaml

# Restore Traffic
kubectl scale deployment $APP -n $NS --replicas=1
flux resume kustomization $APP -n $NS
flux resume helmrelease $APP -n $NS

# Remove local temp file
rm restore-shell.yaml
```
