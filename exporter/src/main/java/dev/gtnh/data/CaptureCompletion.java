package dev.gtnh.data;

import java.io.IOException;

/** Serializes the final manifest move and failure decision. */
final class CaptureCompletion {
    private boolean settled;

    interface Publication { void publish() throws IOException; }

    synchronized boolean publish(Publication publication) throws IOException {
        if (settled) return false;
        publication.publish();
        settled = true;
        return true;
    }

    synchronized boolean fail() {
        if (settled) return false;
        settled = true;
        return true;
    }
}
