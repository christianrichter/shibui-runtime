{{/* The worker's Job template (k8s R4, D35; worker R24, R25), never applied itself: the operator reads it from the
ConfigMap factory-worker-job at its start (operator R2) and creates a Job from it per FactoryJob's pod, named, with the
workers' image, the job file and a deadline (operator R9); while `orchestrator.jobDelivery` is `queue`, the starter
reads it too and creates a Job per waiting message (starter R12 to R14, k8s D39). k8s never retries a worker (worker
R22), and deletes a finished Job, with its pod and its log, an hour after it ended (operator D8). A worker that fails
leaves the end of its log as its terminated message (operator R5). No ServiceAccount token, which the operator and the
starter check (k8s D8); with `serviceAccount.enabled`, the ServiceAccount of api and the workers, which carries their
AWS role (R2, R4; worker D41). The Secret `secrets.envDocker`, and nothing else of the factory's Secrets; no raw
sockets on the bridge it shares with other pods (worker D25); spread over the nodes (R4). FACTORY_GIT_NAME and
FACTORY_GIT_EMAIL only when `git.name` and `git.email` are set (worker D40). The workspace's three files come from the
ConfigMap factory-conf, mounted by subPath at the paths the code reads (D34). */}}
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
      {{- if .Values.serviceAccount.enabled }}
      serviceAccountName: {{ .Values.serviceAccount.name }}
      {{- end }}
      automountServiceAccountToken: false
      enableServiceLinks: false
      terminationGracePeriodSeconds: 10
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
      containers:
        - name: factory-worker
          imagePullPolicy: IfNotPresent
          command: [tini, --, python3, -m, shibui_runtime.factory.worker]
          terminationMessagePolicy: FallbackToLogsOnError
          envFrom:
            - secretRef:
                name: {{ .Values.secrets.envDocker }}
          env:
            - name: AMQP_URL
              value: amqp://factory-worker:factory-worker@rabbitmq/
            - name: AWS_REGION
              value: {{ .Values.awsRegion | quote }}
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
      volumes:
        - name: conf
          configMap:
            name: factory-conf
{{- end }}
