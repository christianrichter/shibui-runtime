"""From M8b the result sidecar (worker R40, D49; k8s R4, D42): a native sidecar of each worker's pod, the only container
of the pod that mounts its ServiceAccount's token. It writes the worker's `result.json` into the job's `JobResult` and
answers the worker. It imports nothing of the factory but `contracts`, and nothing imports it."""
