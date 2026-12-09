package io.crichter.shibuiruntime.operator.reconciler;

import io.crichter.shibuiruntime.operator.resource.FactoryJob;
import io.crichter.shibuiruntime.operator.resource.FactoryJobPhase;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.Collection;
import java.util.Comparator;
import java.util.List;
import java.util.concurrent.locks.ReentrantLock;
import java.util.function.Supplier;

/**
 * The starts of all FactoryJobs: the lock each start runs under, so that a pool never has more `Starting` and `Running`
 * FactoryJobs than its limit (operator R6, D10, D11), and the pause (R7), held in the operator's memory.
 */
final class Launches {
    static final Duration PAUSE = Duration.ofSeconds(60);

    // R6: the oldest first, by creation time, then by name (creation time has one-second resolution)
    private static final Comparator<FactoryJob> OLDEST_FIRST = Comparator.comparing((FactoryJob factoryJob) ->
                    Instant.parse(factoryJob.getMetadata().getCreationTimestamp()))
            .thenComparing(factoryJob -> factoryJob.getMetadata().getName());

    private final Clock clock;
    private final ReentrantLock lock = new ReentrantLock();
    private volatile Instant pausedUntil = Instant.EPOCH;

    Launches(Clock clock) {
        this.clock = clock;
    }

    /** What is left of the pause, zero when there is none. */
    Duration pauseLeft() {
        Duration left = Duration.between(clock.instant(), pausedUntil);
        return left.isNegative() ? Duration.ZERO : left;
    }

    /** R7: no Job is created for 60 seconds from now; called under the lock. Returns the pause's end. */
    Instant pause() {
        Instant until = clock.instant().plus(PAUSE);
        if (until.isAfter(pausedUntil)) {
            pausedUntil = until;
        }
        return pausedUntil;
    }

    /** D11: runs a start, or a pause, while no other runs. */
    <T> T locked(Supplier<T> action) {
        lock.lock();
        try {
            return action.get();
        } finally {
            lock.unlock();
        }
    }

    /** R5: a FactoryJob without a phase yet is `Pending`. */
    static FactoryJobPhase phase(FactoryJob factoryJob) {
        if (factoryJob.getStatus() == null || factoryJob.getStatus().getPhase() == null) {
            return FactoryJobPhase.Pending;
        }
        return factoryJob.getStatus().getPhase();
    }

    /**
     * R6, D10: whether a slot of the FactoryJob's pool is free for it: it is among the oldest `Pending` ones of its pool,
     * as many as the pool has fewer `Starting` and `Running` ones than the limit. One being deleted is never started
     * (R15b).
     */
    static boolean admits(FactoryJob factoryJob, Collection<FactoryJob> all, int limit) {
        String pool = factoryJob.getSpec().getPool();
        List<FactoryJob> ofPool = all.stream()
                .filter(other -> pool.equals(other.getSpec().getPool()))
                .toList();
        long active = ofPool.stream()
                .filter(other -> phase(other) == FactoryJobPhase.Starting || phase(other) == FactoryJobPhase.Running)
                .count();
        List<String> pending = ofPool.stream()
                .filter(other -> phase(other) == FactoryJobPhase.Pending && !other.isMarkedForDeletion())
                .sorted(OLDEST_FIRST)
                .map(other -> other.getMetadata().getName())
                .toList();
        int rank = pending.indexOf(factoryJob.getMetadata().getName());
        return rank >= 0 && rank < limit - active;
    }
}
