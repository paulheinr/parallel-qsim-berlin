package org.matsim.routing;

import ch.sbb.matsim.config.SwissRailRaptorConfigGroup;
import ch.sbb.matsim.routing.pt.raptor.RaptorTimetableProvider;
import ch.sbb.matsim.routing.pt.raptor.SwissRailRaptor;
import com.google.inject.Injector;
import io.grpc.Server;
import io.grpc.ServerBuilder;
import io.grpc.health.v1.HealthCheckResponse.ServingStatus;
import io.grpc.netty.shaded.io.grpc.netty.NettyServerBuilder;
import io.grpc.protobuf.services.HealthStatusManager;
import io.grpc.protobuf.services.ProtoReflectionServiceV1;
import org.apache.logging.log4j.LogManager;
import org.apache.logging.log4j.Logger;
import org.matsim.api.core.v01.Scenario;
import org.matsim.application.MATSimAppCommand;
import org.matsim.core.config.Config;
import org.matsim.core.config.ConfigUtils;
import org.matsim.core.controler.AbstractModule;
import org.matsim.core.controler.ControlerDefaultsModule;
import org.matsim.core.controler.NewControlerModule;
import org.matsim.core.controler.OutputDirectoryHierarchy;
import org.matsim.core.controler.corelisteners.ControlerDefaultCoreListenersModule;
import org.matsim.core.scenario.ScenarioByInstanceModule;
import org.matsim.core.scenario.ScenarioUtils;
import org.matsim.pt.transitSchedule.api.TransitSchedule;
import org.matsim.pt.transitSchedule.api.TransitStopFacility;
import org.matsim.schemas.io.types.Coordinate;
import org.matsim.schemas.services.routing.v1.Request;
import org.matsim.schemas.services.routing.v1.RoutingServiceGrpc;
import org.matsim.schemas.services.routing.v1.TimetableServiceGrpc;
import picocli.CommandLine.Command;
import picocli.CommandLine.Option;

import java.io.IOException;
import java.net.InetSocketAddress;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import java.util.Random;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;

/**
 * gRPC routing server for the Rust simulation, see the routing API {@code matsim/services/routing/v1/routing.proto} of matsim-schemas.
 * <p>
 * Loads the scenario of a MATSim config (network, transit schedule, vehicles; no plans), creates one pt
 * router per worker thread and only then opens the port, so a connection means the server is ready. The
 * standard gRPC health service reports {@code SERVING} from then on. The server stops on the
 * {@code Shutdown} call of a client or when the JVM is terminated.
 * <p>
 * With {@code useTimetableUpdates} in the config group {@code swissRailRaptor}, the server also receives the timetable
 * stream ({@code TimetableService}). The server creates both services next to each other: the
 * {@link TimetableUpdateService} fills the {@link TimetableVersions}, the {@link RoutingService} reads them.
 */
@Command(name = "matsim-rust-router", mixinStandardHelpOptions = true,
        description = "Answers routing requests of matsim-rust with MATSim's pt router.")
public final class RoutingServer implements MATSimAppCommand {
    private static final Logger log = LogManager.getLogger(RoutingServer.class);

    @Option(names = "--config", required = true,
            description = "MATSim config with network, transit schedule and routing parameters. Plans and counts are not read.")
    private String config;

    @Option(names = "--output", defaultValue = RoutingUtils.DEFAULT_OUTPUT, description = "Output directory (default: ${DEFAULT-VALUE}).")
    private Path output;

    @Option(names = "--threads", defaultValue = "" + RoutingUtils.DEFAULT_THREADS, description = "Number of routing threads (default: ${DEFAULT-VALUE}).")
    private int threads;

    @Option(names = "--port", defaultValue = "" + RoutingUtils.DEFAULT_PORT, description = "Port to listen on, 0 for any free port (default: ${DEFAULT-VALUE}).")
    private int port;

    @Option(names = "--request-log", description = "Write one line per routing request with its durations to <output>/requests.csv.gz.")
    private boolean requestLog;

    @Option(names = "--timetable-log", description = "Write one line per timetable delta and iteration start with its timestamps to "
            + "<output>/timetable.csv.gz.")
    private boolean timetableLog;

    @Option(names = "--warmup-requests", defaultValue = "0", description = "Before the port opens, route this many requests "
            + "between random stops of the transit schedule on the routing threads, so that the JIT has compiled the routing "
            + "before the first request of the simulation. They are not in the request log (default: ${DEFAULT-VALUE}).")
    private int warmupRequests;

    static final String REQUEST_LOG_FILE = "requests.csv.gz";
    static final String TIMETABLE_LOG_FILE = "timetable.csv.gz";

    /**
     * System property of MATSim ({@link org.matsim.utils.FeatureFlags#preferLocalDTDs()}): read the DTDs of the input
     * files from the MATSim jar instead of the internet.
     */
    private static final String PREFER_LOCAL_DTDS = "matsim.preferLocalDtds";
    /**
     * Seed and departure times (s) of the warm-up requests.
     */
    private static final long WARMUP_SEED = 4711;
    private static final int WARMUP_FIRST_DEPARTURE = 5 * RoutingUtils.SECONDS_PER_HOUR;
    private static final int WARMUP_LAST_DEPARTURE = 22 * RoutingUtils.SECONDS_PER_HOUR;

    public static void main(String[] args) {
        new RoutingServer().execute(args);
    }

    @Override
    public Integer call() throws Exception {
        // Compute nodes of clusters often have no internet: each DTD would wait for its timeout (5 s on Lise).
        if (System.getProperty(PREFER_LOCAL_DTDS) == null) {
            System.setProperty(PREFER_LOCAL_DTDS, "true");
        }
        log.info("Starting router with config {}, output {}, {} threads, port {}", config, output, threads, port);
        Config matsimConfig = prepareConfig(ConfigUtils.loadConfig(config), output);

        RequestLog requests = requestLog ? RequestLog.open(output.resolve(REQUEST_LOG_FILE)) : RequestLog.OFF;
        TimetableLog timetable = timetableLog ? TimetableLog.open(output.resolve(TIMETABLE_LOG_FILE)) : TimetableLog.OFF;
        Running router = start(matsimConfig, new InetSocketAddress(port), threads, requests, timetable, warmupRequests);
        Runtime.getRuntime().addShutdownHook(new Thread(router::stop, "router-jvm-shutdown"));
        router.awaitTermination();
        log.info("Router stopped");
        return 0;
    }

    /**
     * Adapts a MATSim config for the router: no plans and counts, single-threaded MATSim internals (the
     * routers are thread locals), and the given output directory.
     */
    static Config prepareConfig(Config config, Path output) throws IOException {
        Files.createDirectories(output);
        config.controller().setOutputDirectory(output.toString());
        config.controller().setOverwriteFileSetting(OutputDirectoryHierarchy.OverwriteFileSetting.overwriteExistingFiles);
        config.global().setNumberOfThreads(1);
        config.plans().setInputFile(null);
        config.counts().setInputFile(null);
        return config;
    }

    /**
     * Loads the scenario, creates the routers of all {@code threads} worker threads and starts the server on all
     * addresses at {@code port}. Returns once the server accepts requests.
     */
    static Running start(Config config, int port, int threads) throws IOException, InterruptedException, ExecutionException {
        return start(config, new InetSocketAddress(port), threads);
    }

    /**
     * Like {@link #start(Config, int, int)}, but on {@code address}. Tests bind to the loopback address: with port 0
     * on all addresses, the system may pick a port that another process holds on 127.0.0.1, and a client of localhost
     * then reaches that process instead of the router.
     */
    static Running start(Config config, InetSocketAddress address, int threads) throws IOException, InterruptedException, ExecutionException {
        return start(config, address, threads, RequestLog.OFF);
    }

    /**
     * Like {@link #start(Config, InetSocketAddress, int)}; {@code requestLog} is closed when the router stops.
     */
    static Running start(Config config, InetSocketAddress address, int threads, RequestLog requestLog) throws IOException, InterruptedException, ExecutionException {
        return start(config, address, threads, requestLog, TimetableLog.OFF);
    }

    /**
     * Like {@link #start(Config, InetSocketAddress, int, RequestLog)}, with a log of the timetable stream; both logs are
     * closed when the router stops.
     */
    static Running start(Config config, InetSocketAddress address, int threads, RequestLog requestLog, TimetableLog timetableLog)
            throws IOException, InterruptedException, ExecutionException {
        return start(config, address, threads, requestLog, timetableLog, 0);
    }

    /**
     * Like {@link #start(Config, InetSocketAddress, int, RequestLog, TimetableLog)}, with {@code warmupRequests}
     * requests before the server starts, see {@link #warmUp}.
     */
    static Running start(Config config, InetSocketAddress address, int threads, RequestLog requestLog, TimetableLog timetableLog,
                         int warmupRequests) throws IOException, InterruptedException, ExecutionException {
        AtomicReference<Running> running = new AtomicReference<>();
        Services services = createServices(config, () -> running.get().stop(), requestLog, timetableLog);
        ExecutorService executor = createExecutor(services.routing(), threads);
        services.routing().useRoutingExecutor(executor);
        if (warmupRequests > 0) {
            warmUp(services, executor, warmupRequests);
        }
        HealthStatusManager health = new HealthStatusManager();

        ServerBuilder<?> builder = NettyServerBuilder.forAddress(address)
                .addService(services.routing())
                .addService(health.getHealthService())
                .addService(ProtoReflectionServiceV1.newInstance())
                .addStreamTracerFactory(new ArrivalTracer())
                .executor(executor);
        services.timetable().ifPresent(builder::addService);
        Server server = builder.build().start();
        running.set(new Running(server, executor, health, requestLog, timetableLog));
        health.setStatus("", ServingStatus.SERVING);
        health.setStatus(RoutingServiceGrpc.SERVICE_NAME, ServingStatus.SERVING);
        if (services.timetable().isPresent()) {
            health.setStatus(TimetableServiceGrpc.SERVICE_NAME, ServingStatus.SERVING);
        }

        log.info("Router listening on port {}", server.getPort());
        return running.get();
    }

    /**
     * Routes {@code n} requests without timetable version between random stop facilities of the transit schedule (fixed
     * seed), departing between 5:00 and 22:00, on the routing threads of {@code executor}, so that the JIT has compiled
     * the routing and the building of the responses before the first request of the simulation. Not warmed up: the
     * transport of gRPC (Netty), which starts with the server, and the routing on a timetable version, which only the
     * timetable stream brings. A request that fails is counted, not thrown. Returns the number of failed requests.
     */
    static int warmUp(Services services, ExecutorService executor, int n) throws InterruptedException, ExecutionException {
        List<TransitStopFacility> stops = services.schedule().getFacilities().values().stream()
                .filter(stop -> stop.getLinkId() != null)
                .toList();
        if (stops.isEmpty()) {
            log.warn("Warm-up skipped: the transit schedule has no stops with a link");
            return 0;
        }
        log.info("Warm-up: routing {} requests", n);
        Random random = new Random(WARMUP_SEED);
        long start = System.nanoTime();
        List<Future<Boolean>> results = new ArrayList<>(n);
        for (int i = 0; i < n; i++) {
            Request request = warmupRequest(stops.get(random.nextInt(stops.size())), stops.get(random.nextInt(stops.size())),
                    WARMUP_FIRST_DEPARTURE + random.nextInt(WARMUP_LAST_DEPARTURE - WARMUP_FIRST_DEPARTURE));
            results.add(executor.submit(() -> {
                try {
                    services.routing().warmUp(request);
                    return true;
                } catch (RuntimeException e) {
                    log.debug("Warm-up request failed", e);
                    return false;
                }
            }));
        }
        int failed = 0;
        for (Future<Boolean> result : results) {
            failed += result.get() ? 0 : 1;
        }
        log.info("Warm-up: {} requests in {} s, {} failed", n, String.format("%.1f", (System.nanoTime() - start) / 1e9), failed);
        return failed;
    }

    private static Request warmupRequest(TransitStopFacility from, TransitStopFacility to, int departure) {
        return Request.newBuilder()
                .setPersonId("warmup")
                .setFromLinkId(from.getLinkId().toString())
                .setFrom(Coordinate.newBuilder().setX(from.getCoord().getX()).setY(from.getCoord().getY()))
                .setToLinkId(to.getLinkId().toString())
                .setTo(Coordinate.newBuilder().setX(to.getCoord().getX()).setY(to.getCoord().getY()))
                .setMode(RoutingUtils.ROUTING_MODE)
                .setDepartureTimeNs(departure * RoutingUtils.NANOS_PER_SECOND)
                .setNowNs(departure * RoutingUtils.NANOS_PER_SECOND)
                .build();
    }

    /**
     * The gRPC services of a router: the routing service, and with timetable updates the receiver of the timetable
     * stream. Both share only the {@link TimetableVersions}. {@code schedule} is the transit schedule of the scenario,
     * for the warm-up.
     */
    record Services(RoutingService routing, Optional<TimetableUpdateService> timetable, TransitSchedule schedule) {
    }

    /**
     * Loads the scenario of {@code config} (network, transit schedule, ...) and creates the services. With timetable
     * updates, the timetable versions are built on the data of the raptors of the injector: its factory caches the
     * data, so all routers and the versions use the same instance. {@code onShutdown} runs, in a new thread, when a
     * client calls {@code Shutdown}.
     */
    static Services createServices(Config config, Runnable onShutdown) {
        return createServices(config, onShutdown, RequestLog.OFF);
    }

    /**
     * Like {@link #createServices(Config, Runnable)}, with a log of the requests.
     */
    static Services createServices(Config config, Runnable onShutdown, RequestLog requestLog) {
        return createServices(config, onShutdown, requestLog, TimetableLog.OFF);
    }

    /**
     * Like {@link #createServices(Config, Runnable, RequestLog)}, with a log of the timetable stream.
     */
    static Services createServices(Config config, Runnable onShutdown, RequestLog requestLog, TimetableLog timetableLog) {
        Scenario scenario = ScenarioUtils.loadScenario(config);
        Injector injector = createInjector(scenario);
        TimetableVersions versions = null;
        if (ConfigUtils.addOrGetModule(config, SwissRailRaptorConfigGroup.class).isUseTimetableUpdates()) {
            versions = new TimetableVersions(injector.getInstance(SwissRailRaptor.class).getUnderlyingData(), timetableLog);
        }
        log.info("Timetable updates are {}", versions == null ? "off" : "on");
        return new Services(new RoutingService(injector, versions, onShutdown, requestLog),
                versions == null ? Optional.empty() : Optional.of(new TimetableUpdateService(versions)), scenario.getTransitSchedule());
    }

    /**
     * The injector of {@link org.matsim.core.controler.ControllerUtils#createAdhocInjector}, with the
     * {@link RequestTimetableProvider}, which routes a request on the version in its routing attributes.
     */
    static Injector createInjector(Scenario scenario) {
        return org.matsim.core.controler.Injector.createInjector(scenario.getConfig(), AbstractModule.override(
                List.of(new NewControlerModule(), new ControlerDefaultCoreListenersModule(), new ControlerDefaultsModule(), new ScenarioByInstanceModule(scenario)),
                new AbstractModule() {
                    @Override
                    public void install() {
                        bind(RaptorTimetableProvider.class).toInstance(new RequestTimetableProvider());
                    }
                }));
    }

    /**
     * A fixed pool whose threads each create their router before the server starts. A fixed pool starts a
     * new thread for every task until it has all of its threads, so each thread runs exactly one init.
     */
    private static ExecutorService createExecutor(RoutingService service, int threads)
            throws InterruptedException, ExecutionException {
        log.info("Initializing {} routing threads", threads);
        AtomicInteger counter = new AtomicInteger();
        ExecutorService executor = Executors.newFixedThreadPool(threads,
                r -> new Thread(r, "router-" + counter.getAndIncrement()));
        List<Future<?>> inits = new ArrayList<>();
        for (int i = 0; i < threads; i++) {
            inits.add(executor.submit(service::init));
        }
        for (Future<?> init : inits) {
            init.get();
        }
        return executor;
    }

    /**
     * A started router.
     */
    static final class Running {
        private final Server server;
        private final ExecutorService executor;
        private final HealthStatusManager health;
        private final RequestLog requestLog;
        private final TimetableLog timetableLog;

        private Running(Server server, ExecutorService executor, HealthStatusManager health, RequestLog requestLog,
                        TimetableLog timetableLog) {
            this.requestLog = requestLog;
            this.timetableLog = timetableLog;
            this.server = server;
            this.executor = executor;
            this.health = health;
        }

        int port() {
            return server.getPort();
        }

        /**
         * Stops accepting requests, lets running ones finish for up to {@link RoutingUtils#STOP_TIMEOUT_SECONDS} s and stops the worker threads.
         */
        synchronized void stop() {
            if (server.isShutdown()) {
                return;
            }
            log.info("Stopping router");
            health.enterTerminalState();
            server.shutdown();
            try {
                if (!server.awaitTermination(RoutingUtils.STOP_TIMEOUT_SECONDS, TimeUnit.SECONDS)) {
                    server.shutdownNow();
                }
            } catch (InterruptedException e) {
                server.shutdownNow();
                Thread.currentThread().interrupt();
            }
            executor.shutdownNow();
            closeLogs();
        }

        void awaitTermination() throws InterruptedException {
            server.awaitTermination();
            executor.shutdown();
            executor.awaitTermination(RoutingUtils.STOP_TIMEOUT_SECONDS, TimeUnit.SECONDS);
            closeLogs();
        }

        private void closeLogs() {
            requestLog.close();
            timetableLog.close();
        }
    }
}
