package dev.gtnh.data;

import static org.junit.Assert.*;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import org.junit.Test;

public final class CaptureCompletionTest {
    @Test
    public void timeoutBeforePublicationPreventsManifest() throws Exception {
        Path directory = Files.createTempDirectory("capture-timeout").resolve("snapshot");
        try (SnapshotWriter writer = new SnapshotWriter(directory)) {
            writer.prepareManifest(Jsons.object("snapshot_id", "test"));
            CaptureCompletion completion = new CaptureCompletion();
            CountDownLatch timeoutFinished = new CountDownLatch(1);
            ExecutorService threads = Executors.newSingleThreadExecutor();
            try {
                Future<Boolean> timeout = threads.submit(() -> {
                    boolean won = completion.fail();
                    timeoutFinished.countDown();
                    return won;
                });
                assertTrue(timeoutFinished.await(5, TimeUnit.SECONDS));
                assertTrue(timeout.get(5, TimeUnit.SECONDS));
                assertFalse(completion.publish(writer::publishPreparedManifest));
                assertFalse(Files.exists(directory.resolve("manifest.json")));
            } finally { threads.shutdownNow(); }
        }
    }

    @Test
    public void publicationInProgressWinsBeforeTimeout() throws Exception {
        Path directory = Files.createTempDirectory("capture-published").resolve("snapshot");
        try (SnapshotWriter writer = new SnapshotWriter(directory)) {
            writer.prepareManifest(Jsons.object("snapshot_id", "test"));
            CaptureCompletion completion = new CaptureCompletion();
            CountDownLatch publishing = new CountDownLatch(1);
            CountDownLatch release = new CountDownLatch(1);
            ExecutorService threads = Executors.newFixedThreadPool(2);
            try {
                Future<Boolean> published = threads.submit(() -> completion.publish(() -> {
                    publishing.countDown();
                    try {
                        if (!release.await(5, TimeUnit.SECONDS)) throw new java.io.IOException("test timed out");
                    } catch (InterruptedException error) {
                        Thread.currentThread().interrupt();
                        throw new java.io.IOException(error);
                    }
                    writer.publishPreparedManifest();
                }));
                assertTrue(publishing.await(5, TimeUnit.SECONDS));
                Future<Boolean> timeout = threads.submit(completion::fail);
                release.countDown();
                assertTrue(published.get(5, TimeUnit.SECONDS));
                assertFalse(timeout.get(5, TimeUnit.SECONDS));
                assertTrue(Files.exists(directory.resolve("manifest.json")));
            } finally { release.countDown(); threads.shutdownNow(); }
        }
    }

    @Test
    public void failedPublicationAllowsFailureToSettle() throws Exception {
        CaptureCompletion completion = new CaptureCompletion();
        assertThrows(java.io.IOException.class, () -> completion.publish(() -> { throw new java.io.IOException(); }));
        assertTrue(completion.fail());
        assertFalse(completion.fail());
    }
}
