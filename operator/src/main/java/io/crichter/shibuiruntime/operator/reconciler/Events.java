package io.crichter.shibuiruntime.operator.reconciler;

import io.fabric8.kubernetes.api.model.Event;
import io.fabric8.kubernetes.api.model.EventBuilder;
import io.fabric8.kubernetes.api.model.HasMetadata;
import io.fabric8.kubernetes.api.model.ObjectReferenceBuilder;
import io.fabric8.kubernetes.client.KubernetesClient;
import io.fabric8.kubernetes.client.KubernetesClientException;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.concurrent.ThreadLocalRandom;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * The events the operator writes (R16 on a FactoryJob, R27 and R29 on a PlaybookRun or a RunMessage, R34 and R35 on a
 * Playbook, R39 and R40 on a Workspace): each in the core group, created under a name of its own, and logged. An event
 * that can't be written is logged and doesn't fail the reconcile, whose status write has happened.
 */
final class Events {
    static final String COMPONENT = "factory-operator";
    static final String NORMAL = "Normal";
    static final String WARNING = "Warning";
    private static final Logger log = LoggerFactory.getLogger(Events.class);

    private Events() {}

    static void write(
            KubernetesClient client, Instant now, HasMetadata resource, String type, String reason, String message) {
        String name = resource.getMetadata().getName();
        if (WARNING.equals(type)) {
            log.warn("{}: {}: {}", name, reason, message);
        } else {
            log.info("{}: {}: {}", name, reason, message);
        }
        String at = now.truncatedTo(ChronoUnit.SECONDS).toString();
        Event event = new EventBuilder()
                .withNewMetadata()
                .withName(name + "."
                        + Long.toHexString(ThreadLocalRandom.current().nextLong()))
                .withNamespace(resource.getMetadata().getNamespace())
                .endMetadata()
                .withInvolvedObject(new ObjectReferenceBuilder()
                        .withApiVersion(resource.getApiVersion())
                        .withKind(resource.getKind())
                        .withName(name)
                        .withNamespace(resource.getMetadata().getNamespace())
                        .withUid(resource.getMetadata().getUid())
                        .build())
                .withType(type)
                .withReason(reason)
                .withMessage(message)
                .withFirstTimestamp(at)
                .withLastTimestamp(at)
                .withCount(1)
                .withNewSource()
                .withComponent(COMPONENT)
                .endSource()
                .withReportingComponent(COMPONENT)
                .build();
        try {
            client.resource(event).create();
        } catch (KubernetesClientException e) {
            log.warn("{}: the event {} could not be written: {}", name, reason, e.getMessage());
        }
    }
}
