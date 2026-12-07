package org.matsim.routing;

import io.grpc.Status;
import org.apache.logging.log4j.LogManager;
import org.apache.logging.log4j.Logger;
import org.matsim.schemas.io.types.Leg;
import org.matsim.schemas.io.types.PtRouteDescription;
import org.matsim.schemas.services.routing.v1.Request;
import org.matsim.schemas.services.routing.v1.Response;
import org.matsim.schemas.services.routing.v1.SnapshotVersion;

import java.io.BufferedWriter;
import java.io.IOException;
import java.io.OutputStreamWriter;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HexFormat;
import java.util.List;
import java.util.Locale;
import java.util.zip.GZIPOutputStream;

/**
 * One line per finished routing request (answered or failed) in a gzipped CSV file, with the durations of the request.
 * Requests are finished by several threads, so {@link #record} is synchronized. {@link #OFF} records nothing.
 */
final class RequestLog implements AutoCloseable {
    private static final Logger log = LogManager.getLogger(RequestLog.class);

    static final RequestLog OFF = new RequestLog(null);

    static final String HEADER = "request_id,person,departure_time,now,iteration,snapshot_id,from_link,to_link,mode,status,"
            + "wait_ms,routing_ms,total_ms,pt_line,pt_route,pt_boarding,pt_access_stop,pt_egress_stop,arrival,"
            + "arrival_ns,start_ns,ready_ns,routing_start_ns,sent_ns";

    private final BufferedWriter writer;
    private boolean closed;

    private RequestLog(BufferedWriter writer) {
        this.writer = writer;
    }

    /**
     * Creates {@code file} (gzip) and writes the header.
     */
    static RequestLog open(Path file) throws IOException {
        BufferedWriter writer = new BufferedWriter(new OutputStreamWriter(new GZIPOutputStream(Files.newOutputStream(file)), StandardCharsets.UTF_8));
        writer.write(HEADER);
        writer.newLine();
        return new RequestLog(writer);
    }

    /**
     * The stamps of one request, readings of {@link System#nanoTime()}; null if not known: {@code arrival} for calls
     * that did not come through gRPC, {@code ready} for requests that did not wait, {@code routingStart} for requests
     * that were not routed.
     *
     * @param arrival      the call arrived at the transport, see {@link ArrivalTracer}
     * @param start        the handler started
     * @param ready        the timetable version became available
     * @param routingStart right before the router was called
     * @param sent         after the response or the error was handed to gRPC
     */
    record Stamps(Long arrival, long start, Long ready, Long routingStart, long sent) {
    }

    /**
     * @param status   null for ok
     * @param response null if the request failed
     */
    void record(Request request, Status.Code status, Response response, long waitNs, long routingNs, long totalNs, Stamps stamps) {
        if (writer == null) {
            return;
        }
        SnapshotVersion version = request.getSnapshotVersion();
        boolean versioned = request.hasSnapshotVersion();
        String[] pt = {"", "", "", "", ""};
        String arrival = "";
        if (response != null && response.getLegsCount() > 0) {
            for (Leg leg : response.getLegsList()) {
                if (leg.hasPtRoute()) {
                    PtRouteDescription d = leg.getPtRoute().getInformation();
                    pt = new String[]{d.getTransitLineId(), d.getTransitRouteId(), seconds(d.getBoardingTimeNs()), d.getAccessFacilityId(), d.getEgressFacilityId()};
                    break;
                }
            }
            Leg last = response.getLegs(response.getLegsCount() - 1);
            arrival = seconds(last.getDepTimeNs() + last.getTravTimeNs());
        }
        List<String> fields = List.of(HexFormat.of().formatHex(request.getRequestId().toByteArray()), request.getPersonId(),
                seconds(request.getDepartureTimeNs()), seconds(request.getNowNs()),
                versioned ? Integer.toString(version.getIteration()) : "", versioned ? Long.toString(version.getSnapshotId()) : "",
                request.getFromLinkId(), request.getToLinkId(), request.getMode(), status == null ? "ok" : status.name(),
                millis(waitNs), millis(routingNs), millis(totalNs), pt[0], pt[1], pt[2], pt[3], pt[4], arrival,
                unix(stamps.arrival()), unix(stamps.start()), unix(stamps.ready()), unix(stamps.routingStart()), unix(stamps.sent()));
        StringBuilder line = new StringBuilder();
        for (String field : fields) {
            line.append(escape(field)).append(',');
        }
        line.setLength(line.length() - 1);
        synchronized (this) {
            if (closed) {
                return;
            }
            try {
                writer.write(line.toString());
                writer.newLine();
            } catch (IOException e) {
                log.warn("Could not write to the request log: {}", e.toString());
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
            log.warn("Could not close the request log: {}", e.toString());
        }
    }

    private static String unix(Long nanoTime) {
        return nanoTime == null ? "" : Long.toString(RoutingUtils.unixNs(nanoTime));
    }

    private static String seconds(long ns) {
        return String.format(Locale.ROOT, "%.3f", ns / 1e9);
    }

    private static String millis(long ns) {
        return String.format(Locale.ROOT, "%.3f", ns / 1e6);
    }

    private static String escape(String field) {
        if (field.indexOf(',') < 0 && field.indexOf('"') < 0 && field.indexOf('\n') < 0 && field.indexOf('\r') < 0) {
            return field;
        }
        return '"' + field.replace("\"", "\"\"") + '"';
    }
}
