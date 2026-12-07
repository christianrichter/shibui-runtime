{{/* R1's two labels, the name given, and no other (k8s D35): on every object, pod template and claim template */}}
{{- define "factory.labels" -}}
app.kubernetes.io/name: {{ . }}
app.kubernetes.io/part-of: factory
{{- end }}

{{/* The runtime image, <repository>:<tag>, both required; the tag defaults to the chart's appVersion, which only a
published chart has (k8s R5, D35, D37) */}}
{{- define "factory.image" -}}
{{- $repository := required "image.repository is required: the factory's image, without its tag" .Values.image.repository -}}
{{- $tag := required "image.tag is required: the tag of the factory's image" (.Values.image.tag | default .Chart.AppVersion) -}}
{{- printf "%s:%v" $repository $tag -}}
{{- end }}

{{/* The operator's image, <operator.image.repository>:<tag>; the tag defaults to the runtime image's, `image.tag`, else
the chart's appVersion, the same commit, and is required as that one is (k8s R5, D35; operator R21) */}}
{{- define "factory.operatorImage" -}}
{{- $tag := required "image.tag is required: the tag of the factory's image" (.Values.operator.image.tag | default .Values.image.tag | default .Chart.AppVersion) -}}
{{- printf "%s:%v" .Values.operator.image.repository $tag -}}
{{- end }}

{{/* repos.toml: workspace.repos, required and not empty, as its `repos` table (k8s D35) */}}
{{- define "factory.reposToml" -}}
{{- if not .Values.workspace.repos -}}
{{- fail "workspace.repos is required: the repos a job can target, at least one, each with its url" -}}
{{- end -}}
{{- dict "repos" .Values.workspace.repos | toToml -}}
{{- end }}

{{/* mcp-servers.json: workspace.mcpServers as its `mcpServers` object, `{}` when absent (k8s D35) */}}
{{- define "factory.catalog" -}}
{{- dict "mcpServers" (.Values.workspace.mcpServers | default dict) | toPrettyJson -}}
{{- end }}

{{/* The playbooks' ConfigMaps (k8s D35; playbooks R1), given workspace.playbooks: each mounted read-only as its
folder in api and orchestrator, not optional */}}
{{- define "factory.playbookMounts" -}}
{{- range . }}
- name: playbook-{{ . }}
  mountPath: /opt/factory/conf/playbooks/{{ . }}
  readOnly: true
{{- end }}
{{- end }}

{{- define "factory.playbookVolumes" -}}
{{- range . }}
- name: playbook-{{ . }}
  configMap:
    name: factory-playbook-{{ . }}
{{- end }}
{{- end }}
