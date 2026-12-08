{{/* The worker's Job template (k8s R4, D35; worker R24, R25), never applied itself: the operator reads it from the
ConfigMap factory-worker-job at its start (operator R2) and creates a Job from it per FactoryJob's pod, named, with the
workers' image, the job file and a deadline (operator R9). k8s never retries a worker (worker R22), and deletes a
finished Job, with its pod and its log, an hour after it ended (operator D8). A worker that fails leaves the end of its
log as its terminated message (operator R5). No ServiceAccount token, which the operator checks (k8s D8); with
`serviceAccount.enabled`, the ServiceAccount of api and the workers, which carries their AWS role (R2, R4; worker D41).
The Secret `secrets.envDocker`, and nothing else of the factory's Secrets; no raw sockets on the bridge it shares with
other pods (worker D25); spread over the nodes (R4). FACTORY_GIT_NAME and FACTORY_GIT_EMAIL only when `git.name` and
`git.email` are set (worker D40). The workspace's three files come from the ConfigMap factory-conf, mounted by subPath
at the paths the code reads (D34). From M8 two probes (R4, D41; worker R37, R38): the liveness probe fails once the
alive file the worker touches is 300 seconds old or missing, and then writes the marker the operator reads to the
termination file (operator D21); the readiness probe waits for the ready file, the job's start (operator D22). */}}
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
