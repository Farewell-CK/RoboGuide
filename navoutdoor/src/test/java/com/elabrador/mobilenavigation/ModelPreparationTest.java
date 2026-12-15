package com.elabrador.mobilenavigation;

import org.junit.Test;
import org.junit.Rule;
import org.junit.rules.TemporaryFolder;
import java.io.File;
import java.util.concurrent.*;
import java.util.concurrent.atomic.*;
import static org.junit.Assert.*;

public class ModelPreparationTest {
    @Rule public TemporaryFolder temp = new TemporaryFolder();

    @Test public void cacheSurvivesCleanupAndNeverMixesGenerations() throws Exception {
        File legacy = temp.newFolder("cache", "swin");
        File root = temp.newFolder("no_backup");
        assertTrue(new File(legacy,"ready-v2-a").createNewFile());
        assertTrue(new File(legacy,"driver.bin").createNewFile());
        File dir = ModelPreparation.cache(legacy, root);
        assertEquals(root, dir.getParentFile());
        assertFalse(legacy.exists());
        assertTrue(legacy.mkdir());
        assertTrue(new File(legacy,"unrelated").createNewFile());
        assertEquals(dir, ModelPreparation.cache(legacy, root));
        assertFalse(new File(dir,"unrelated").exists());
        assertTrue(new File(dir,"ready-v2-a").exists());
        assertTrue(new File(dir,"driver.bin").exists());
    }

    @Test public void coldOwnerFinishesBeforeNextLoadsAndClosedScreenSkips() throws Exception {
        ExecutorService exec = Executors.newFixedThreadPool(3);
        CountDownLatch entered = new CountDownLatch(1), release = new CountDownLatch(1), queued = new CountDownLatch(2);
        AtomicBoolean alive = new AtomicBoolean(true), built = new AtomicBoolean(false);
        try {
            Future<?> first = exec.submit(() -> {
                ModelPreparation.prepare(() -> true, () -> {
                    entered.countDown();
                    assertTrue(release.await(5,TimeUnit.SECONDS));
                    built.set(true);
                    return null;
                });
                return null;
            });
            assertTrue(entered.await(5,TimeUnit.SECONDS));
            Future<?> next = exec.submit(() -> {
                queued.countDown();
                ModelPreparation.prepare(() -> true, () -> { assertTrue(built.get()); return null; });
                return null;
            });
            Future<?> stale = exec.submit(() -> {
                queued.countDown();
                ModelPreparation.prepare(alive::get, () -> { fail("closed screen started compilation"); return null; });
                return null;
            });
            assertTrue(queued.await(5,TimeUnit.SECONDS));
            alive.set(false);
            release.countDown();
            for (Future<?> task : new Future<?>[]{first,next,stale}) task.get(5,TimeUnit.SECONDS);
        } finally { release.countDown(); exec.shutdownNow(); }
    }
}
