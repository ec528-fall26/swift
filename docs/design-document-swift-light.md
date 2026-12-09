# Design Document

## 1. Architecture

`swift_light` is a three-tier object store laid out the way upstream Swift is: a client, a proxy
tier, and a set of storage nodes, with no metadata master anywhere in the path. Placement comes
from a consistent-hashing ring that every proxy holds a copy of, so any proxy can answer "where
does this object live?". The ring is stored on disk, so it survives a crash.
For each object the ring yields an ordered list of servers that may
hold it: the primary first, then the remaining replicas, then a set of substitutes further down
the list.  
A client asks the proxy for that list, then talks to the storage nodes directly.

<img src="Pictures/swift-light-architecture-actual.png" width="1000">

### Read in Swift Light

A read begins with the proxy, which maps the object's key to its fan from the ring. The client
takes that list and reads from the primary (`fan[0]`) first; only if the primary is unreachable or
does not hold the key does it move on, trying the secondaries and then the handoff servers in
turn. Whenever a server other than the primary supplies the object, the client notes the fallback 
so the caller can distinguish a normal read from one that is still catching up.

<img src="Pictures/swift-light-read-path.png" width="600">

### Write in Swift Light

A write also starts with the same proxy lookup, but then fans out: the client sends the change to
the whole replica set at once and counts the servers that durably accepted it.
If the replica set comes up short because a replica is down, the handoff servers further down the fan are tried
in order until the quorum is met -- the sloppy quorum -- and a write still succeeds while a
replica is down. If the quorum is never reached, the command fails.

<img src="Pictures/swift-light-write-path.png" width="600">

### Adding/Removing a node to/from the cluster

The ring builder first saves the target ring. By default, one data server
accounts for 100 virtual nodes. Adding or removing it changes 100 points on
the ring. We apply 50 changes at a time and save the live ring after each
batch. This gives us three saves per membership change, one for the target
and two for the live ring.

The next batch's placement is known before the objects move. A background
thread writes and syncs `ring.json.temp` while the main thread copies the
objects. The main thread waits for the writer with `join()`. If either
operation fails, the temporary ring is not installed. Once both succeed,
`os.replace()` installs the new ring and the builder syncs the directory.
After an interruption, rerunning the same change resumes from the last
saved ring towards the stored target. The unfinished batch may need to
be repeated.

<img src="Pictures/exp6-ring-save-optimization.png" width="600">

### Atomic save

Ring metadata, server configuration, and object contents are saved by writing a
temporary file in the destination directory, flushing and synchronizing its contents,
then atomically replacing the destination. Readers see the previous complete file or
the new complete file instead of a partially written replacement. The system also
attempts to synchronize the containing directory. This applies to each local file;
it does not make an update atomic across all replicas. Deletes are a plain unlink in
both write modes: there is no half-written content to prevent, so a delete does not
pay for a temporary file and a rename.

## 2. Design decisions

### Ring-based placement

We use a consistent-hashing ring to produce an ordered server list from the object's
key. This keeps placement deterministic without maintaining a separate location record
for every object. Compared with Swift's partition and device-management logic, our
ring is simpler so we can focus on placement and replication in a small cluster.

### Direct client-to-server transfers

The proxy returns placement information, and the client transfers object data directly
with storage servers. Unlike routing object data through the proxy as Swift does,
this separates the lookup from the data transfer and makes the request path easier to
follow. The client therefore handles replica attempts and fallback itself.

### Two acknowledged copies

Our default cluster has three storage servers and requires two distinct servers to
acknowledge a write. Requiring only one copy would provide less redundancy, while
requiring all three would prevent writes whenever one server is unavailable. The
client tries substitutes when necessary, but this acknowledgement threshold does not
provide strong consistency or guarantee that a read returns the newest version.

### Temporary files instead of overwriting in place

We use atomic replacement to avoid exposing partially written files. This carries the
same principle as the RingBuilder bug fix into Swift Light's metadata and object
writes. Experiments 0 and 6 measure what this costs with and without objects
to migrate. Directory synchronization is best-effort, so we do not claim
unconditional power-loss durability.

## 3. Setup

### Hardware Assumptions

| | |
| --- | --- |
| OS | Linux |
| Python | 3.12 |
| Disk | A few GB.|
| Free ports | `8000` (proxy, for clients), `8010` (proxy, for data servers), `9001`–`9003` (the three data servers), and `9100` (the joining server in experiment 6).|

```bash
git clone -b FinalDemo_Optimization https://github.com/ec528-fall26/swift.git
cd swift
```

### Using the team's LightSail instance

The team has a LightSail instance with Ubuntu 24.04 with setup completed.
It is possible to access the instance `SwiftLight` after accepting the email invitation to the team's
AWS project. This can be done by clicking `Connect using SSH` in the LightSail dashboard.

### Starting the cluster

`deploy.py` is the entry point of the system. For experimenting basic functions, it starts the cluster with
three data servers, and a write succeeds once two data servers acknowledge it.

```bash
cd /home/ubuntu/swift
# First terminal
python3 src/swift_light/deploy.py up

# Second terminal, from the same checkout
cd /home/ubuntu/swift
python3 src/swift_light/deploy.py status
```

### Shutting down

```bash
python3 src/swift_light/deploy.py down
```

### Exit codes

| Code | Meaning |
| --- | --- |
| `0` | The command succeeded. |
| `1` | The command ran but the cluster misbehaved: a process died, the ring does not describe the cluster asked for, nothing answered in time, or a write reached fewer than `replicate_count` replicas. |
| `77` | The command could not be attempted: bad arguments, a port already in use, or a ring that cannot be built. |

## 4. Running the experiments

Experiments 0, 1, 2 and 6 need a deployed cluster. Experiments 3, 4 and 5 run the
test suites on temporary state. Once the setup process is completed, all of them can be run in a
separate terminal.

Experiments 1 and 2 also expect the team's files `SwiftLightFiles/Hello.txt`.

### Experiment 0: what atomic mode costs in operation

| | |
| --- | --- |
| Supports | Compares end-to-end latency for writes, deletes, joins and leaves under the two write modes. The ring changes run without objects to migrate. |
| Command | `python3 experiments/swift_light/exp0_atomic_overhead.py --mode atomic` |
| Expected runtime | Roughly 20 minutes |
| Expected output | A per-case table (cases, failures, seconds, ms/case, p50/p95/p99, cases/second), the ring writes and the cost of one, and `every case succeeded`. |
| Requires | The cluster deployed in the mode `--mode` names; the experiment is run once per mode. |

Run `deploy.py up` in the first terminal and the experiment in the second.
Use the same directory in both terminals. Wait for the cluster to start
before running each case and stop it before changing modes.

#### How to run the experiment

```bash
cd /path/to/swift

# First terminal
python3 src/swift_light/deploy.py up non_atomic

# Second terminal
python3 experiments/swift_light/exp0_atomic_overhead.py --mode non_atomic --json non_atomic.json
echo "exit=$?"
python3 src/swift_light/deploy.py down

# First terminal
python3 src/swift_light/deploy.py up atomic

# Second terminal
python3 experiments/swift_light/exp0_atomic_overhead.py --mode atomic --json atomic.json
echo "exit=$?"
python3 src/swift_light/deploy.py down
```

#### In the team's LightSail instance

```bash
cd /home/ubuntu/swift

# First terminal
python3 src/swift_light/deploy.py up non_atomic

# Second terminal
python3 experiments/swift_light/exp0_atomic_overhead.py --mode non_atomic --json non_atomic.json
echo "exit=$?"
python3 src/swift_light/deploy.py down

# First terminal
python3 src/swift_light/deploy.py up atomic

# Second terminal
python3 experiments/swift_light/exp0_atomic_overhead.py --mode atomic --json atomic.json
echo "exit=$?"
python3 src/swift_light/deploy.py down
```

Runs 10,000 cases against the running cluster: 80% on data (half writing a file,
half deleting one written earlier) and 20% on the ring (half adding a data
server, half removing one).  

One file write includes the client's placement lookup and the writes to
the replicas. A join or leave includes the target save and both batch
saves. The table gives the mean time per operation in our run.

| Operation | Non-atomic | Atomic |
| --- | --- | --- |
| File write | 53.16 ms | 60.71 ms |
| File delete | 52.99 ms | 51.23 ms |
| Node join | 43.08 ms | 62.70 ms |
| Node leave | 42.08 ms | 61.43 ms |

<img src="Pictures/exp0-optimized.png" width="600">

Atomic writes took 7.55 ms longer on average. A join took 19.62 ms longer
and a leave 19.35 ms longer. Both modes unlink the file on a delete.

Each case is a real request to a deployed cluster, so its time includes TCP setup
and HTTP overhead as well as the save itself. The absolute per-case numbers are
therefore not comparable to Experiment 5's in-process timings; only the atomic and
non-atomic runs of this experiment are compared with each other, on the same machine.

### Experiment 1: acknowledged replicas return the uploaded bytes

| | |
| --- | --- |
| Supports | The configured number of distinct servers acknowledge the upload, and each returns the uploaded bytes on an immediate direct read. This does not verify crash or power-loss survival. |
| Command | `python3 experiments/swift_light/exp1_write_file.py` |
| Expected runtime | Seconds. |
| Expected output |`wrote '<key>' to 2/2 replicas` |

#### How to run the experiment

```bash
cd /path/to/swift

python3 experiments/swift_light/exp1_write_file.py
echo "exit=$?"
```

#### In the team's LightSail instance

```bash
cd /home/ubuntu/swift

python3 experiments/swift_light/exp1_write_file.py
echo "exit=$?"
```

This uploads `SwiftLightFiles/Hello.txt` into the cluster under the path
`MyTxtFiles/Hello.txt`, which the cluster files as the key
`<login>-MyTxtFiles-Hello.txt`.

### Experiment 2: a read returns the same bytes

| | |
| --- | --- |
| Supports | The client returns bytes identical to the reference and reports its source. Primary failure is not forced, so a normal run does not verify fallback behavior. |
| Command | `python3 experiments/swift_light/exp2_read_file.py` |
| Expected runtime | Seconds. |
| Expected output | `fetched '<key>' (<n> bytes) from <server> (primary)` |
| Requires | Experiment 1 to have run first. |

#### How to run the experiment

```bash
cd /path/to/swift

python3 experiments/swift_light/exp2_read_file.py
echo "exit=$?"
```

Optional: to take a look at the downloaded file

```bash
cd /path/to/swift/SwiftLightFiles

<your favorite text editor> Hello_downloaded.txt
```

#### In the team's LightSail instance

```bash
cd /home/ubuntu/swift

python3 experiments/swift_light/exp2_read_file.py
echo "exit=$?"
```

Optional: to take a look at the downloaded file

```bash
cd /home/ubuntu/swift/SwiftLightFiles

emacs Hello_downloaded.txt
```

This downloads `MyTxtFiles/Hello.txt` into `SwiftLightFiles/Hello_downloaded.txt`
and checks it byte-for-byte against the original `SwiftLightFiles/Hello.txt`, so
a short read or a stale replica fails instead of passing quietly.

### Experiment 3: the unit test suite passes

| | |
| --- | --- |
| Supports | Each component behaves as specified on its own: the client's path-to-key mapping, the ring's layout and placement, the data server's file store and HTTP routes, and the proxy's heartbeat monitor. |
| Command | `python3 experiments/swift_light/exp3_unit_tests.py [MODE]` |
| Expected runtime | Under 15 seconds. |
| Expected output | `Ran 62 tests`, `OK`, `[exp3] OK`, and `RESULT: PASS` under atomic mode. |
| Requires | Python 3.12 and a writable temporary directory. No deployed cluster is needed. |

The 62 tests cover the client (11), data servers (30) and proxy (21).
Two checks in `src/test/proxy/test_ring_rebalance.py` cover the optimization.
`test_a_batch_flushes_its_scratch_ring_off_the_moving_thread` checks that
the thread moving the objects does not write the temporary ring.
`test_a_failed_scratch_write_never_commits_the_batch` checks that a failed
write leaves the previous ring in place.

#### How to run the experiment

```bash
cd /path/to/swift

# atomic:
python3 experiments/swift_light/exp3_unit_tests.py
echo "exit=$?"

# non-atomic: some tests would fail
python3 experiments/swift_light/exp3_unit_tests.py non_atomic
echo "exit=$?"
```

#### In the team's LightSail instance

```bash
cd /home/ubuntu/swift

# atomic:
python3 experiments/swift_light/exp3_unit_tests.py
echo "exit=$?"

# non-atomic: some tests would fail
python3 experiments/swift_light/exp3_unit_tests.py non_atomic
echo "exit=$?"
```

#### Atomic-save and crash-injection tests

These are the nine checks that fail under `non_atomic`. The first test runs
four subtests, one per failure stage (`write`, `flush`, `fsync`, `replace`),
and each is reported separately.

| Test case | Description |
| --- | --- |
| `AtomicSaveTests.test_handled_failures_preserve_old_contents_and_remove_temporary_files` (`stage=write`) | A failure while writing the temporary file must leave the old object intact, with no leftover temporary file and a working retry. |
| `AtomicSaveTests.test_handled_failures_preserve_old_contents_and_remove_temporary_files` (`stage=flush`) | A failure during the flush must leave the old object intact. |
| `AtomicSaveTests.test_handled_failures_preserve_old_contents_and_remove_temporary_files` (`stage=fsync`) | A failure during the sync must leave the old object intact. |
| `AtomicSaveTests.test_handled_failures_preserve_old_contents_and_remove_temporary_files` (`stage=replace`) | A failure at the replace must leave the old object intact. |
| `AtomicSaveTests.test_successful_save_orders_real_io_before_atomic_replacement` | A successful save writes, flushes, syncs and closes before it replaces anything. |
| `AtomicSaveTests.test_readers_see_old_before_replacement_and_new_after` | A reader sees the old object until the replace, then the new one, never a mixture. |
| `CrashAtomicityTests.test_a_kill_while_writing_the_temporary_file_preserves_the_old_contents` | A writer hard-killed half-way through the temporary file must leave the old object intact, and a later save must still succeed. |
| `CrashAtomicityTests.test_a_kill_before_replacement_preserves_the_old_contents` | A writer hard-killed with the temporary file complete but not yet renamed must leave the old object intact. |
| `CrashAtomicityTests.test_a_kill_after_replacement_publishes_the_new_contents` | A writer hard-killed just after the rename must leave the complete new object, never a mixture. |

### Experiment 4: the service integration test suite passes

| | |
| --- | --- |
| Supports | The services work together end to end: a push reaches a quorum of real replicas, a pull returns the stored bytes and falls back through the fan, and the proxy answers placement and reports health for its live members. |
| Command | `python3 experiments/swift_light/exp4_integration_tests.py [MODE]` |
| Expected runtime | Under 60 seconds. |
| Expected output | `Ran 27 tests`, `OK`, `[exp4] OK`, and `RESULT: PASS` under atomic mode. |
| Requires | Python 3.12 and localhost connections. No deployed cluster and no `SwiftLightFiles/Hello.txt`. |

#### How to run the experiment

```bash
cd /path/to/swift

# atomic:
python3 experiments/swift_light/exp4_integration_tests.py
echo "exit=$?"

# non-atomic: 
python3 experiments/swift_light/exp4_integration_tests.py non_atomic
echo "exit=$?"
```

#### In the team's LightSail instance

```bash
cd /home/ubuntu/swift

# atomic:
python3 experiments/swift_light/exp4_integration_tests.py
echo "exit=$?"

# non-atomic:
python3 experiments/swift_light/exp4_integration_tests.py non_atomic
echo "exit=$?"
```

#### Ring save atomicity tests

| Test case | Description | Fails under `non_atomic` |
| --- | --- | --- |
| `service_integration_test/test_ring_atomicity.py` :: `RingReplacementTests.test_a_torn_ring_file_never_reaches_routing` | With a half-written `ring.json` on disk, a live proxy keeps serving the ring it already loaded, so a partial file never changes placement. | No |
| `service_integration_test/test_ring_atomicity.py` :: `RingReplacementTests.test_a_complete_replacement_ring_is_picked_up_whole` | After an atomic replacement, the next request uses the new ring in one step, never a mix of the old and new layout. | No |

### Experiment 5: a write and a read stay inside the latency baseline

| | |
| --- | --- |
| Supports | One write and one read stay inside the design proposal's performance baseline: p95 write latency `<= 50 ms` and p95 read latency `<= 20 ms`, metrics 1 and 3 of its baseline table. |
| Command | `python3 experiments/swift_light/exp5_latency.py` |
| Expected runtime | About a second. |
| Expected output | A two-row timing table (cases, failures, mean, std dev, p50/p95/p99, max), a `PASS` per row, `Ran 2 tests`, `OK`, `[exp5] OK`, and `RESULT: PASS`. |
| Requires | Python 3.12 and a writable temporary directory. No deployed cluster, no input file, and no earlier experiment. |

#### How to run the experiment

```bash
cd /path/to/swift

python3 experiments/swift_light/exp5_latency.py
echo "exit=$?"
```

#### In the team's LightSail instance

```bash
cd /home/ubuntu/swift

python3 experiments/swift_light/exp5_latency.py
echo "exit=$?"
```

The measurement is a test in `src/test/performance_eval/`, and the experiment script
runs it.  

#### Note
1. In `design-proposal`, the third metric measures sustained acknowledged writes. `exp0` covers it with 4,000 write cases.
2. IO in this test is much faster than in `exp0` because this script runs the performance test in process, with no sockets at all:
it calls placement and the file stores directly, so a case pays only the backend's own work.
`exp0` drives a deployed cluster over HTTP, so every case also pays TCP setup and request overhead, and a case is three requests.
That overhead is why `exp0`'s per-case numbers are much higher.
3. This suite takes no `MODE` argument: it measures the atomic backend, and
`performance_eval/test_backend_latency.py` :: `BackendLatencyTests.test_a_timed_write_reaches_every_replica`
asserts that every server's store is atomic, so it would fail if the run were forced non-atomic.

### Experiment 6: a membership change that moves real objects

| | |
| --- | --- |
| Supports | Measures the time spent saving the ring on the main thread during a membership change with real object transfers. |
| Command | `python3 experiments/swift_light/exp6_migration_overhead.py --mode atomic` |
| Expected runtime | About 10 minutes per mode at the defaults (30 changes, 100 objects seeded). |
| Expected output | A two-row table (cases, failed, seconds, ms/case, std dev, p50/p95/p99, cases/s), a `data movement` line, a `ring saves` line (total, ms per change, ms per ring write), and `every case succeeded`. |
| Requires | The cluster up, deployed in the mode `--mode` names. No client traffic while it runs. |

#### How to run the experiment

The current `atomic` mode prepares the temporary ring in parallel. To run
the sequential version with the same experiment script, make a separate
copy of the current sources and take just the ring implementation from
`62d12c1`, the parent of the optimization commit `6670724`. Run the
following commands in the first terminal with the cluster stopped:

```bash
cd /path/to/swift
sequential=$(mktemp -d)
git archive HEAD src experiments/swift_light | tar -x -C "$sequential"
ring=src/swift_light/proxy_server/consistent_hashing_ring.py
git show "62d12c1:$ring" > "$sequential/$ring"
echo "$sequential"
```

Use two terminals as in experiment 0. In the first terminal, start the
cluster from the course repository. In the second, set `sequential` to the
directory printed above and run the commands from the same repository.
Each run uses the deployment and experiment from the same directory.
The experiment rebalances a copy of the ring.

```bash
# First terminal
python3 src/swift_light/deploy.py up non_atomic

# Second terminal
python3 experiments/swift_light/exp6_migration_overhead.py --mode non_atomic --json direct.json
echo "exit=$?"
python3 src/swift_light/deploy.py down

# First terminal
(cd "$sequential" && python3 src/swift_light/deploy.py up atomic)

# Second terminal
(cd "$sequential" && python3 experiments/swift_light/exp6_migration_overhead.py --mode atomic --json sequential.json)
echo "exit=$?"
(cd "$sequential" && python3 src/swift_light/deploy.py down)

# First terminal
python3 src/swift_light/deploy.py up atomic

# Second terminal
python3 experiments/swift_light/exp6_migration_overhead.py --mode atomic --json parallel.json
echo "exit=$?"
python3 src/swift_light/deploy.py down
```

#### In the team's LightSail instance

Use `/home/ubuntu/swift` in both terminals in place of `/path/to/swift`.
Keep port `9100` free for the joining server. Leave the object keys, node
addresses and joining port unchanged and compare the copy counts across
runs. The sequential report is in `$sequential/sequential.json`.

#### Results

We measured 15 joins and 15 leaves per configuration. The `ring saves`
line gives the mean time per membership change over the 30 cases.

| Write mode | Mean ring-save time per membership change |
| --- | --- |
| Non-atomic | 22.0 ms |
| Atomic without parallelization | 39.7 ms |
| Atomic with parallelization | 21.7 ms |

<img src="Pictures/exp6-ring-saves-per-write.png" width="600">

The timer counts the target save and the calls on the main thread that
save or install each batch. It excludes object copies, the background
write and any wait for the writer to finish. Overlapping the write with
migration reduced the measured ring-save time by 18.0 ms per change
(45.3%). The result applies only to those timed calls. Total migration
time also depends on the objects moved. The 0.3 ms difference from direct
writes is too small to establish a speed advantage.

## 5. Claims and limitations

### Claims

The experiments check object contents, exercise failure cases and measure
what atomic saves cost with and without data migration.

- **Acknowledged replicas contain the uploaded bytes:** Experiment 1 checks that the
  configured number of distinct servers acknowledge the upload and that each returns
  the original bytes on an immediate direct read. It does not establish crash survival.
- **Downloads match the original file:** Experiment 2 checks the downloaded file
  byte-for-byte against the reference and reports which server supplied it. It does
  not force a primary failure or establish that fallback works during failures.
- **Atomic mode costs a little more per write:** Experiment 0 runs 10,000 cases
  (file writes, deletes, node joins and node leaves) against a deployed cluster in
  each mode and reports per-case milliseconds, p50/p95/p99 and cases per second.
  Atomic writes took 7.55 ms longer per object and joins and leaves took
  about 20 ms longer per change when there were no objects to move.
- **A batch can prepare its ring while objects move:** Experiment 6 measured
  39.7 ms per change for sequential atomic saves and 21.7 ms with the
  background writer. The measurement covers the main thread's ring-save
  calls. Experiment 3 checks that a failed temporary write prevents the
  batch from being installed.
- **One write and one read stay inside the latency baseline:** Experiment 5 times
  100 writes and 100 reads one at a time against a real ring and real file stores
  and reports p95 10.93 ms for writes and 2.83 ms for reads, against the 50 ms and
  20 ms budgets. The measurement runs in process, with no sockets at all, so these
  are the backend's own placement, storage and durable-write costs -- a floor for
  the client-visible latency, which is higher by whatever the HTTP stack and the
  TCP setup add. It is not a load test; the sustained acknowledged-write metric
  is measured separately by Experiment 0, over the network.
- **The specified behaviours hold under the tests' scenarios:** Experiment 3 runs the
  unit suites and experiment 4 the service integration suite. A passing run shows
  placement, quorum writes with substitute fallback, read fallback, atomic-save
  safety -- including a writer hard-killed mid-write, before the rename and after
  it -- and persistence behaving as those tests specify. These are checks of the
  described scenarios, not evidence about the deployed cluster under failure, and
  the hard kill is not power loss: the operating system stays up.

### Limitations

- Swift uses SQLite for its metadata: each account and container server keeps the object
listings in a local SQLite database, and the replicator reads those databases to find and
repair stale copies. We left this out because it is irrelevant to what we are testing: the
current experiments cover acknowledged replica contents and normal downloads, not listing or container
operations and not background replication.
- The system doesn't have partition tolerance logic for the proxy, so if proxy fails, the whole
system becomes unavailable.
- The system does not distinguish admin from regular clients, so anyone can perform admin operations to the cluster
(add/remove nodes). This is fine since this system is essentially a test bench, but such logic should not be allowed
in production.
- Adding or removing a node has no fault tolerance: the migration copies each object only from
its arc's old primary, so a data server that has already died cannot be drained or replaced.
`remove-node` refuses to run while that server is not answering, and `add-node` cannot rebuild
its objects from the surviving replicas. If the process driving the migration crashes partway
through, the migration stops halfway and has to be re-run, and until it is, the ring and the
objects can be out of step.

### Changes from the design proposal

- **Quorum modes:** the proposal planned a strict mode (every replica must
  accept) and a sloppy mode, with the acknowledgement count chosen per data
  class. Swift Light implements the sloppy quorum only, with one replica count
  for the whole cluster (`deploy.py up --replicas`). The experiments measure
  the cost of atomic saves, which does not depend on the quorum mode.
- **Performance baseline:** the proposal named `experiments/latency.sh`, a
  p99 write latency and 1,000 acknowledged writes per second. Experiment 5
  measures p95 write and read latency against the proposal's baseline table,
  and experiment 0 measures sustained acknowledged writes (4,000 write cases)
  against a deployed cluster.
- **Comparison poster:** the planned `slides/poster.pdf` comparing Swift with
  PostgreSQL became the [blog post](blog-post.md), which compares Swift's
  temporary-file approach with Raft's append-only log.
