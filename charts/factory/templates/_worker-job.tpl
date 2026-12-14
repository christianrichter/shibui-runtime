{{/* The worker's Job template (k8s R4, D35; worker R24, R25), never applied itself: the operator reads it from the
ConfigMap factory-worker-job at its start (operator R2) and creates a Job from it per FactoryJob's pod, named, with the
workers' image on its container and its init container, the job file and a deadline (operator R9). k8s never retries a
worker (worker R22), and deletes a finished Job, with its pod and its log, an hour after it ended (operator D8). A
worker that fails leaves the end of its log as its terminated message (operator R5). The pod runs as the ServiceAccount
factory-worker (worker-rbac.yaml), whose Role may only patch jobresults and which carries the workers' AWS role (R2,
D42; worker D41), and keeps `automountServiceAccountToken: false`, which the operator checks (D8): from M8b only the
result sidecar, the init container `result-sidecar` (a native sidecar, `restartPolicy: Always`), mounts a token,
through the projected volume `token`, which the operator allows in it alone (operator R2). The sidecar runs as uid 1001
with a read-only root and no capability, takes its JobResult's name from the pod's `factoryjob` label, which the
operator sets, and shares the `emptyDir` `result` with the worker's container, where the worker hands it the result
(worker R39, R40, D49); its resources are R6's, fixed here. The Secret `secrets.envDocker`, and nothing else of the
factory's Secrets; no raw sockets on the bridge it shares with other pods (worker D25); spread over the nodes (R4).
FACTORY_GIT_NAME and FACTORY_GIT_EMAIL only when `git.name` and `git.email` are set (worker D40). The workspace's three
files come from the ConfigMap factory-conf, mounted by subPath at the paths the code reads (D34). From M8 two probes
(R4, D41; worker R37, R38): the liveness probe fails once the alive file the worker touches is 300 seconds old or
missing, and then writes the marker the operator reads to the termination file (operator D21); the readiness probe
waits for the ready file, the job's start (operator D22). From M9 a grace period of 60 seconds, where every other pod
keeps 10 (D44): on SIGTERM, which a cancel sends by deleting the FactoryJob, as do a deadline and a drain, the worker
stops its run and uploads its session and artifacts (worker D50, R41). */}}
{{- define "factory.workerJob" -}}
apiVersion: batch/v1
kind: Job
metadata:
  labels:
    {{- include "factory.labels" "factory-worker" | nindent 4 }}
spec:
  backoffLimit: 0
  ttlSecondsAfterFinished: 3600
  template:
    metadata:
      labels:
        {{- include "factory.labels" "factory-worker" | nindent 8 }}
    spec:
      restartPolicy: Never
      serviceAccountName: factory-worker
      automountServiceAccountToken: false
      enableServiceLinks: false
      terminationGracePeriodSeconds: 60
      securityContext:
        seccompProfile:
          type: RuntimeDefault
      topologySpreadConstraints:
        - maxSkew: 1
          topologyKey: kubernetes.io/hostname
          whenUnsatisfiable: ScheduleAnyway
          labelSelector:
            matchLabels:
              app.kubernetes.io/name: factory-worker
      initContainers:
        - name: result-sidecar
          restartPolicy: Always
          imagePullPolicy: IfNotPresent
          command: [tini, --, python3, -m, shibui_runtime.factory.sidecar]
          env:
            - name: FACTORY_RESULT_DIR
              value: /opt/factory/result
            - name: FACTORY_RESULT_NAME
              valueFrom:
                fieldRef:
                  fieldPath: metadata.labels['shibui-runtime.crichter.io/factoryjob']
          securityContext:
            runAsUser: 1001
            runAsGroup: 1001
            runAsNonRoot: true
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: [ALL]
          resources:
            requests:
              cpu: 10m
              memory: 32Mi
            limits:
              cpu: 200m
              memory: 128Mi
          volumeMounts:
            - name: result
              mountPath: /opt/factory/result
            - name: token
              mountPath: /var/run/secrets/kubernetes.io/serviceaccount
              readOnly: true
      containers:
        - name: factory-worker
          imagePullPolicy: IfNotPresent
          command: [tini, --, python3, -m, shibui_runtime.factory.worker]
          terminationMessagePolicy: FallbackToLogsOnError
          livenessProbe:
            exec:
              command:
                - sh
                - -c
                - >-
                  [ $(( $(date +%s) - $(stat -c %Y /tmp/factory-alive 2>/dev/null || echo 0) )) -lt 300 ]
                  || { printf %s '{"reason":"Hung"}' > /dev/termination-log; exit 1; }
            initialDelaySeconds: 30
            periodSeconds: 30
            timeoutSeconds: 10
            failureThreshold: 1
          readinessProbe:
            exec:
              command: [test, -e, /tmp/factory-ready]
            periodSeconds: 5
            timeoutSeconds: 5
          envFrom:
            - secretRef:
                name: {{ .Values.secrets.envDocker }}
          env:
            - name: AMQP_URL
              value: amqp://factory-worker:factory-worker@rabbitmq/
            - name: AWS_REGION
              value: {{ .Values.awsRegion | quote }}
            - name: FACTORY_RESULT_DIR
              value: /opt/factory/result
            {{- with .Values.git.name }}
            - name: FACTORY_GIT_NAME
              value: {{ . | quote }}
            {{- end }}
            {{- with .Values.git.email }}
            - name: FACTORY_GIT_EMAIL
              value: {{ . | quote }}
            {{- end }}
          securityContext:
            capabilities:
              drop: [NET_RAW]
          resources:
            {{- toYaml .Values.worker.resources | nindent 12 }}
          volumeMounts:
            - name: conf
              mountPath: /opt/factory/conf/repos.toml
              subPath: repos.toml
              readOnly: true
            - name: conf
              mountPath: /opt/factory/conf/mcp-servers.json
              subPath: mcp-servers.json
              readOnly: true
            - name: conf
              mountPath: /opt/factory/conf/workspace.md
              subPath: workspace.md
              readOnly: true
            - name: result
              mountPath: /opt/factory/result
      volumes:
        - name: conf
          configMap:
            name: factory-conf
        - name: result
          emptyDir: {}
        - name: token
          projected:
            sources:
              - serviceAccountToken:
                  path: token
                  expirationSeconds: 3600
              - configMap:
                  name: kube-root-ca.crt
                  items:
                    - key: ca.crt
                      path: ca.crt
              - downwardAPI:
                  items:
                    - path: namespace
                      fieldRef:
                        fieldPath: metadata.namespace
{{- end }}
