package io.crichter.shibuiruntime.operator.reconciler;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.crichter.shibuiruntime.operator.resource.FactoryJob;
import io.crichter.shibuiruntime.operator.resource.FactoryJobPhase;
import io.crichter.shibuiruntime.operator.resource.FactoryJobStatus;
import java.time.Duration;
import java.util.List;
import org.junit.jupiter.api.Test;

/** Operator R6, R7, R15b and D10: which FactoryJob takes a free slot of its pool, and the pause. */
class LaunchesTest {
    private static FactoryJob factoryJob(int number, String created, FactoryJobPhase phase, String pool) {
        FactoryJob factoryJob = MockCluster.factoryJob(number);
        factoryJob.getMetadata().setCreationTimestamp(created);
        factoryJob.getSpec().setPool(pool);
        if (phase != null) {
            FactoryJobStatus status = new FactoryJobStatus();
            status.setPhase(phase);
            factoryJob.setStatus(status);
        }
        return factoryJob;
    }

    /** Operator R6 and D10: Pending FactoryJobs of a pool, two created in the same second, one without a status. */
    @Test
    void theOldestPendingTakeTheFreeSlots() {
        FactoryJob running = factoryJob(1, "2026-12-07T09:00:00Z", FactoryJobPhase.Running, "default");
        FactoryJob oldest = factoryJob(9, "2026-12-07T10:00:00Z", FactoryJobPhase.Pending, "default");
        FactoryJob sameSecondFirstByName = factoryJob(3, "2026-12-07T10:00:01Z", null, "default");
        FactoryJob sameSecondSecondByName = factoryJob(4, "2026-12-07T10:00:01Z", FactoryJobPhase.Pending, "default");
        List<FactoryJob> all = List.of(sameSecondSecondByName, running, sameSecondFirstByName, oldest);
        assertTrue(Launches.admits(oldest, all, 3));
        assertTrue(Launches.admits(sameSecondFirstByName, all, 3));
        assertFalse(Launches.admits(sameSecondSecondByName, all, 3));
        assertFalse(Launches.admits(sameSecondFirstByName, all, 2));
        assertFalse(Launches.admits(oldest, all, 1));
    }

    /** Operator R6 and D10: a Starting FactoryJob, a Running one of another pool, and a Pending one. */
    @Test
    void theLimitIsPerPool() {
        FactoryJob starting = factoryJob(1, "2026-12-07T09:00:00Z", FactoryJobPhase.Starting, "default");
        FactoryJob elsewhere = factoryJob(2, "2026-12-07T09:00:00Z", FactoryJobPhase.Running, "gpu");
        FactoryJob pending = factoryJob(3, "2026-12-07T10:00:00Z", FactoryJobPhase.Pending, "default");
        assertFalse(Launches.admits(pending, List.of(starting, elsewhere, pending), 1));
        assertTrue(Launches.admits(pending, List.of(starting, elsewhere, pending), 2));
        assertFalse(Launches.admits(starting, List.of(starting, elsewhere, pending), 2));
    }

    /** Operator R6 and R15b: the oldest Pending FactoryJob of a pool being deleted, and a newer one. */
    @Test
    void oneBeingDeletedIsNeverStarted() {
        FactoryJob deleted = factoryJob(1, "2026-12-07T09:00:00Z", FactoryJobPhase.Pending, "default");
        deleted.getMetadata().setDeletionTimestamp("2026-12-07T11:00:00Z");
        FactoryJob next = factoryJob(2, "2026-12-07T10:00:00Z", null, "default");
        List<FactoryJob> all = List.of(deleted, next);
        assertFalse(Launches.admits(deleted, all, 1));
        assertTrue(Launches.admits(next, all, 1));
    }

    /** Operator R7: a pause, and a second one before the first ends. */
    @Test
    void thePauseLastsSixtySeconds() {
        TestClock clock = new TestClock();
        Launches launches = new Launches(clock);
        assertEquals(Duration.ZERO, launches.pauseLeft());
        launches.pause();
        assertTrue(launches.pauseLeft().compareTo(Duration.ofSeconds(59)) > 0);
        clock.advance(Duration.ofSeconds(59));
        assertFalse(launches.pauseLeft().isZero());
        launches.pause();
        clock.advance(Duration.ofSeconds(2));
        assertTrue(launches.pauseLeft().compareTo(Duration.ofSeconds(57)) > 0);
        clock.advance(Duration.ofSeconds(59));
        assertEquals(Duration.ZERO, launches.pauseLeft());
    }
}
