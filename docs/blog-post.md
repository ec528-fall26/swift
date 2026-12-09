# Never Lose a Ring: Making Swift's Ring Saves Atomic, and Building a Test Bench to Prove It

Hank Wang, Abdoul Abdou, Bowen Tan, Jiabao Chen  
Mentor: Andressa Cabistani — Red Hat  
Boston University EC528 Cloud Computing

**Targeted bug:** Launchpad [#1693149](https://bugs.launchpad.net/swift/+bug/1693149) — `RingBuilder.save()` is not atomic

---

## Introduction
    
Swift is an open sourced, highly available, and eventual consistent file storage system. Throughout the semester, a student
team in the Boston University Cloud Computing class worked together to fix a bug related to consistent hashing ring saving
atomicity. For learning and testing purposes, the team built a separate light weighted system, Swift Light, measuring the
performance influence of the bug patch. This post summarizes the team's work for the project.

## Bug reproduction and fix

What happens if Swift runs out of disk space halfway through saving a ring builder? Say we just
added a storage node and are saving the updated builder. We would expect to lose the latest
change and have to add the node again. What surprised us was that we could also lose the
builder we had before adding the node.

Swift uses a ring to determine where to store the replicas of an object. The builder file keeps
the information needed to make changes to that ring, including the devices, their weights and
the current partition assignments. Losing the builder file does not immediately stop the cluster
from serving objects, but it makes the next rebalance difficult.

We traced the problem to two lines in `RingBuilder.save()`:

```python
with open(builder_file, 'wb') as f:
    pickle.dump(self.to_dict(), f, protocol=2)
```

Opening the file in `'wb'` mode clears its contents before `pickle.dump()` writes the first byte.
To reproduce the bug, we saved a valid builder, made a change, then had `pickle.dump()` write
only half of the new data before raising an `OSError`. When we tried to load the builder again,
the old data was gone and the new data was incomplete. We found the same problem in
`CompositeRingBuilder.save()`, which writes the metadata for a ring composed of multiple
component rings using JSON.

For both builders, we moved the write to a temporary file in the same directory as the original.
Once the write finishes, we flush the Python buffer and call `os.fsync()` on the temporary file.
We then use Swift's `renamer()` to replace the original file in one step and sync the directory.
Keeping both files on the same filesystem allows the rename to be atomic. A reader opening the
builder sees either the complete old version or the complete new one.

### Keeping the original file permissions

During review, we ran into another issue. A builder with permissions `0644` could become
`0600` after a successful save. The contents were correct, but users other than the owner
could no longer read the file. Since we were replacing the original file, we were also
replacing its permissions with those of the temporary file.

We updated both builders to read the original file's permission bits and apply them to the
temporary file before the rename. On the first save, there is no previous file to check.
If the file exists but we cannot read or apply its permissions, the save stops and the
original file stays in place.

## Experiments and unit tests

We repeated the partial write experiment with both builders, interrupting the pickle write
for `RingBuilder` and the JSON write for `CompositeRingBuilder`. With the fix in place, each
file matched its original copy byte for byte, both halfway through the write and after the
error. For the composite builder, we went one step further. We loaded the saved metadata,
composed the ring again and checked that each partition still mapped to the same devices.

That left us with a question. What if the process is killed before Python gets a chance to
handle the error? We ran the writer in a separate process and killed it at different points during a save.

| When we killed the writer | What we expected to load |
| --- | --- |
| Halfway through writing the temporary file | The previous builder |
| After flushing the temporary file but before `fsync()` (composite only) | The previous builder |
| After writing the temporary file, just before the rename | The previous builder |
| Immediately after the rename | The updated builder |

The rename is the point at which the new version becomes visible. Killing the writer can leave
a temporary file behind, so we also checked that a later save would still work with that file
in the directory. These experiments simulate a process stopping while the machine stays on.
A power failure is a separate case.

### What happens after a failed save?

We added regression tests directly to Swift's unit test suite for both builders. We made
each step fail in turn, from serialization and flushing to the file `fsync()`, `stat()`,
`chmod()` and rename. We checked that the original file stayed intact and that a retry
could install the update. We even forced the temporary file cleanup to fail to make sure
the caller still received the error that caused the save to fail in the first place.

On the first save, there is no old file to fall back on. We checked that neither builder
left a partial file behind. Since `RingBuilder` assigns an ID on its first save, we also
checked that it reset that ID if the write failed. Once saved, the ID had to stay the
same across subsequent updates.

### What does a reader see?

For both builders, we recorded the order of operations during a successful save. Swift
had to serialize the data, flush it, sync and close the file, rename it, then sync the
parent directory. We opened the builder immediately before and after the rename and
checked that we could load the complete old version followed by the complete new one.
We also tested what happens when the reader and writer run independently. A reader
thread loaded the regular builder during 20 saves. For the composite builder, a separate
process loaded the metadata during 200 saves. Every read had to return a complete version.
Both tests used a single writer.

We tried saving with a relative path, saving a copy under a new name and saving repeatedly
to the same path. We checked that the original stayed intact when saving a copy, that
temporary files did not accumulate and that the pickle and JSON formats stayed compatible.

### Checking file permissions

Suppose a builder starts at `0640`. The owner can read and write it, and the operations
group can read it. A save that changes the mode to `0600` grants no new access, so our
original check would have passed. But the group's monitoring job could no longer read
the builder.

Our revised experiments require an exact match after each of three updates at each of
five modes (`0600`, `0640`, `0644`, `0660` and `0664`) for both builders. We reload each
update to check that the version changed. For the regular builder, the ID must stay the same.

For a new file, we compare its permissions with those of a regular file created under
the same process settings. For example, a `umask` of `0077` rules out all group and
other access. We test that mask and `0022` and `0277` for the regular builder, and
`0022` for the composite builder. These checks cover permission bits only. Ownership
and access control lists are outside their scope.

We submitted the patch for review by the OpenStack Swift community.

The Swift unit tests passed on Zuul. We still wanted to know how much time the extra writes
and syncs added to a save, which led us to build Swift Light.

## How Raft achieves atomicity

The write to temp, flush, then rename is the most straight forward way to achieve atomicity, but not the only way.
Other systems adapt to atomicity with their own design. Raft, for example, utilizes its majority vote and logging 
mechanism to achieve atomicity.

### Logging in Raft

All servers in the cluster record the full history of the data modifications, so the previous version of the data
will never be overwritten. Reads access the last intact version in the log. This automatically ensures atomicity
within a single Raft node. 

```go   
// raft.go line 812
func (r *raft) appendEntry(es ...*pb.Entry) (accepted bool) {
	li := r.raftLog.lastIndex()
	cloned := make([]*pb.Entry, len(es))
	for i := range es {
		// TODO: Consider whether cloning/copying is necessary at all, and aim to eliminate it if possible.
		cloned[i] = proto.Clone(es[i]).(*pb.Entry)
		cloned[i].Term = new(r.Term)
		cloned[i].Index = new(li + 1 + uint64(i))
	}
	// Track the size of this uncommitted proposal.
	if !r.increaseUncommittedSize(cloned) {
		r.logger.Warningf(
			"%x appending new entries to log would exceed uncommitted entry size limit; dropping proposal",
			r.id,
		)
		// Drop the proposal.
		return false
	}

	traceReplicate(r, cloned...)

	// use latest "last" index after truncate/append
	li = r.raftLog.append(cloned...)
	r.send(&pb.Message{To: new(r.id), Type: pb.MsgAppResp.Enum(), Index: new(li)})
	return true
}
```

The only line that modifies the logging data is `li = r.raftLog.append(cloned...)`, which appends logging while preserving
the previous version. Taking benefit from the logging design, Raft achieves atomic write in one line.  
Reading will traverse from the back of the logging, returning the first committed and intact version found.

### What the bug fix does

Swift, as a lightweight storage system, does not store previous versions of the file. Thus, atomicity can only be ensured
by writing to temp and then rename to replace the active file.

```python
try:
 with NamedTemporaryFile(
 mode='wb',
 dir=os.path.dirname(builder_file) or '.',
 prefix=os.path.basename(builder_file),
 delete=False) as fh:
 temp_builder_filename = fh.name
 pickle.dump(self.to_dict(), fh, protocol=2)
 fh.flush()
 os.fsync(fh.fileno())
 renamer(temp_builder_filename,
 builder_file, fsync=True)
```

Rename updates the active file in one step. A crash before the write to temp will not affect what's in disk. The update
is thus treated as it has never been initiated before. During the disk flush, the old file is still active, serving all
traffic until the flush is complete. If a crash happens in this step, the update will fail and the temp file will be
deleted on reboot.

## Swift Light: the test bench

Having the atomicity patch and unit tests varifying that our fix is working properly, the team needs to varify one last
thing: how does our fix perform? Swift is a highly available file system, so if the patch introduces a large overhead,
it will be a direct contradiction to the design principle of availability. To better evalutate the atomicity performance
and facilitate learning, the team constructed Swift Light, a three-tier object store laid out the way upstream Swift is: a client, a proxy
tier, and a set of storage nodes, with no metadata master anywhere in the path. Placement comes
from a consistent-hashing ring that every proxy holds a copy of.
For each object the ring yields an ordered list of servers that may
hold it: the primary first, then the remaining replicas, then a set of substitutes further down
the list. A client asks the proxy for that list, then talks to the storage nodes directly.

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

When adding/removing a node to/from the cluster, a new version of the ring, marking the complete state, is generated.
It's then persisted to disk so that on reboot, this information is not lost. The actual ring then gradually moves
toward that completed version by updating half of the ring at a time. Along with the ring update, actual data transfer happens
in background as well.  
Attempting to reduce the atomic overhead, Swift Light introduces parallelism to the ring saving process. Temp file is
created in parallel with the data migration process, and rename happens after all data transfer.

<img src="Pictures/exp6-ring-save-optimization.png" width="600">

The team did not include this mechanism in the Swift bug fix patch, but the team verified that this technique can improve the
ring save performance to some extent (details in the following section). Future contributors working on performance optimization
can consider extending this parallel-save approach to the upstream Swift ring builder. Doing so would align with Swift's design
principle of availability.

### Atomicity

Swift Light runs in two modes: atomic mode and non-atomic mode. In atomic mode, both the ring write
and the file write are atomic, so a crash mid-update leaves the previous ring and object state intact.
Delete is not atomic across the replica set. Delete is non-atomic in both mode. Because the two modes
differ only in these durability guarantees, running the same workload in both and comparing throughput
and latency isolates the overhead of atomicity and evaluates its performance cost directly.

## Results

### Atomic saving overhead testing

The first performance testing set consists of a series of data IO, testing the atomic saving overhead.
- 4000 file write
- 4000 file delete
- 1000 node join
- 1000 node leave

<img src="Pictures/exp0-optimized.png" width="600">

On a high level, atomic saving performs consistently worse than direct file write. File delete pair is not statistically
significant since the process is identical across two modes. Note that the parallelism optimization for node join/leave
is bypassed by running the test on an empty cluster, so no object copy during the node join/leave process.  
Performing a detailed analysis, file write includes *one* save per case, so we can infer that an atomic saving introduces a
6-7ms overhead. Node join and leave consist of *three* writes per case, and the test reveals an around 20ms overhead,
around three times of the simple file write.

### Durability?

The current ring saving on Swift Light are atomic but not durable; if a crash happens mid-save, half of the ring needs to
be restored on reboot, and for Swift, it's the entire ring. Introducing chunking, persisting to disk multiple times improves
durability, but it significantly increases the saving overhead.

### Parallelism testing

This experiment measures Swift Light's node join/leave process under load. The graph below shows the average **unit**
saving time in different modes for 30 cases.

<img src="Pictures/exp6-ring-saves-per-write.png" width="600">

This test measures the time consumed by just the saving process, which excludes network latency, such as TCP handshake and HTTP overhead,
to reflect a more accurate result. Comparing the non atomic saving and the atomic saving without parallelism,
the ~20ms atomic overhead is still reflected in the result. Atomic saving with parallelism, however, achieves the
optimization it was designed for: because the temp-file write overlaps the data migration, the atomic overhead is hidden
and the atomic mode lands at or below the non-atomic save time.

### For Swift community contributors

The team verified, through experiments in Swift Light, that it is possible to get back the time lost to
atomic overhead, primarily through the parallel save described above. Building on that result, the team
proposes chunking the ring save: instead of persisting the whole ring in a single atomic operation, the ring
is saved in chunks, so a crash during a ring update leaves only the chunk in flight to be recovered.
Recovering part of the ring rather than the entire ring shortens the restart path, and this faster recovery
makes the system more durable. Chunking is not part of this bug fix patch; community developers can take
further investigation, for example tuning the chunk size and measuring how it trades recovery time against
save overhead.

---

Swift Light is an open-source course project for testing and learning purposes, and for all the details about it, check out
[https://github.com/ec528-fall26/swift](https://github.com/ec528-fall26/swift).
