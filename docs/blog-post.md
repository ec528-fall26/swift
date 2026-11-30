# Never Lose a Ring: Making Swift's Ring Saves Atomic, and Building a Test Bench to Prove It

Hank Wang, Abdoul Abdou, Bowen Tan, Aiden Chen  
Mentor: Andressa Cabistani — Red Hat  
Boston University EC528 Cloud Computing

**Targeted bug:** Launchpad [#1693149](https://bugs.launchpad.net/swift/+bug/1693149) — `RingBuilder.save()` is not atomic

---

## Bug reproduction and fix

## Experiments and unit tests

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
it will be a direct contradiction to the design principle of availability. 

## Results and accommodations

