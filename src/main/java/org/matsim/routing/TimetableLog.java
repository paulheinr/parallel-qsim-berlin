package org.matsim.routing;

import org.apache.logging.log4j.LogManager;
import org.apache.logging.log4j.Logger;

import java.io.BufferedWriter;
import java.io.IOException;
import java.io.OutputStreamWriter;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.zip.GZIPOutputStream;

/**
 * One line per iteration start and per delta of the timetable stream in a gzipped CSV file (not per base route), with
 * the stamps of {@link TimetableVersions}: when the message arrived, when it got the lock, when the version was built,
 * and when the waiting requests had been released. Timestamps are unix nanoseconds ({@link RoutingUtils#unixNs}).
 * {@link #OFF} records nothing.
 */
final class TimetableLog implements AutoCloseable {
    private static final Logger log = LogManager.getLogger(TimetableLog.class);

    static final TimetableLog OFF = new TimetableLog(null);

    static final String HEADER = "kind,iteration,snapshot_id,oldest_needed,trips,base_routes,received_ns,locked_ns,applied_ns,settled,done_ns";

    private final BufferedWriter writer;
    private boolean closed;

    private TimetableLog(BufferedWriter writer) {
        this.writer = writer;
    }

    /**
     * Creates {@code file} (gzip) and writes the header.
     */
    static TimetableLog open(Path file) throws IOException {
        BufferedWriter writer = new BufferedWriter(new OutputStreamWriter(new GZIPOutputStream(Files.newOutputStream(file)), StandardCharsets.UTF_8));
        writer.write(HEADER);
        writer.newLine();
        return new TimetableLog(writer);
    }

    /**
     * @param kind       {@code iteration_start} or {@code delta}
     * @param trips      changed departures of a delta, null for an iteration start
     * @param baseRoutes routes of snapshot 0, only for the first iteration start, else null
     * @param received   the times are readings of {@link System#nanoTime()}: the message arrived, the lock was taken, the version was built, and
     *                   the waiting requests were released ({@code done})
     * @param settled    number of waiting versions that this message decided
     */
    void record(String kind, int iteration, int snapshotId, int oldestNeeded, Integer trips, Integer baseRoutes,
                long received, long locked, long applied, int settled, long done) {
        if (writer == null) {
            return;
        }
        String line = kind + ',' + iteration + ',' + snapshotId + ',' + oldestNeeded + ',' + (trips == null ? "" : trips) + ','
                + (baseRoutes == null ? "" : baseRoutes) + ',' + RoutingUtils.unixNs(received) + ',' + RoutingUtils.unixNs(locked) + ','
                + RoutingUtils.unixNs(applied) + ',' + settled + ',' + RoutingUtils.unixNs(done);
        synchronized (this) {
            if (closed) {
                return;
            }
            try {
                writer.write(line);
                writer.newLine();
            } catch (IOException e) {
                log.warn("Could not write to the timetable log: {}", e.toString());
            }
        }
    }

    @Override
    public synchronized void close() {
        if (writer == null || closed) {
            return;
        }
        closed = true;
        try {
            writer.close();
        } catch (IOException e) {
            log.warn("Could not close the timetable log: {}", e.toString());
        }
    }
}
