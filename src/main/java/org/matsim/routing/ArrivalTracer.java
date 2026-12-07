package org.matsim.routing;

import io.grpc.Context;
import io.grpc.Metadata;
import io.grpc.ServerStreamTracer;

/**
 * Stamps the arrival of each call: {@link #newServerStreamTracer} runs in the transport thread when a call arrives,
 * before the call waits in the queue of the server executor, and {@link ServerStreamTracer#filterContext} puts the
 * stamp into the gRPC {@link Context} of the call. A handler reads it with {@code ARRIVAL.get()}; it is null outside a
 * gRPC call (e.g. in tests that call the service directly).
 */
final class ArrivalTracer extends ServerStreamTracer.Factory {
    /**
     * {@link System#nanoTime()} when the call arrived.
     */
    static final Context.Key<Long> ARRIVAL = Context.key("arrival-nano-time");

    @Override
    public ServerStreamTracer newServerStreamTracer(String fullMethodName, Metadata headers) {
        long arrival = System.nanoTime();
        return new ServerStreamTracer() {
            @Override
            public Context filterContext(Context context) {
                return context.withValue(ARRIVAL, arrival);
            }
        };
    }
}
