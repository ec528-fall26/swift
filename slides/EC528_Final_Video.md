# Final Demo Video

---

## Video link

[Final Demo Video (Google Drive)](https://drive.google.com/file/d/17KiF8WxH7VBo0IdQI3xPVPmHOh9epFYK/view?usp=drive_link)

## Script

### 1. The Bug and the Cost

Over the semester our team fixed a bug that corrupts the file holding that map when a save is interrupted, and built a system to measure what the fix costs.

### 2. What Is Atomicity?

But what is atomicity? Start with a bank transfer: fifty dollars leaves one account and arrives in another. The debit needs to be deducted and arrive as a whole — not five thousand, not five hundred, but exactly fifty dollars. It ensures a file never stops halfway and parses into an impossible state. A reader must see the record before the change or the record after it, never something in between.

### 3. Where the Old Code Broke

Swift's ring builder is one pickled dictionary, about 48 kilobytes, and the old code opened that file for writing and dumped straight into it, so for the few milliseconds the dump takes, the only copy of the ring is in an incomplete state. Kill the process there and what is left is a prefix of a valid pickle — not the old ring, not the new ring, and it does not load.

### 4. The Fix, in Four Steps

The fix has four steps. First, write the new state to a scratch file next to the real one, under a different name — same folder, so the switch is local. Second, push it out to the disk and wait until it has actually landed there. Third, rename it to the real name. That rename is the switch: before it the name points at the old file, after it the new one, and there is no state in between, because the half-written copy was never called the real name. Finally, push the rename to the disk too, so a power cut cannot undo it.

We did not make the crash impossible; we made it harmless: every place you can now die is a place where the old file is still good.

### 5. Other Routes to Atomicity: Raft

Of course, there are other ways of achieving atomicity. For example, Raft takes advantage of its schema and gets atomicity for free. Logging in Raft never deletes the old version. Every node keeps an append-only log: a write appends instead of overwriting, and the current value is the last intact entry. A crash mid-append leaves a partial entry at the tail, but recovery discards it, and the reader falls back to the previous complete entry. The old bytes were never touched. You pay in space for the property.

### 6. The Other Half: All or Nothing

Back to the bank transfer. The techniques above only properly deduct and add money. The other half of the transfer is the pair: the debit and the credit are two records, possibly on two machines, and atomic now means all or nothing. Swift, as an eventually consistent system, does not ensure this. In traditional relational databases, this is done with two-phase commit, or 2PC. The coordinator asks every participant if it can commit. Each participant acquires locks and writes its changes to a durable log. If every participant votes yes in phase one, the coordinator logs the commit, tells the participants to commit, and waits for acknowledgments. If any participant votes no or times out, the coordinator tells everyone to roll back and release locks.

### 7. Measuring the Cost: Swift Light

The patch works and the tests pass, but they cannot tell you what it costs, and Swift is built for availability: an expensive fix would disagree with the core design principle, so we built Swift Light, our testbench platform for performance tests. It has a client, a proxy holding the ring, and storage nodes — no metadata master anywhere. For any key the ring yields an ordered list: primary, replicas, then handoffs. Reads go to the primary first and walk down only if they must; writes fan out to the replica set and count durable acks; handoffs fill in when a replica is down, so a write still succeeds with a node missing. It runs in two modes, atomic and non-atomic, so subtracting the run time of one from the other leaves the price of atomicity.

### 8. Test One: The Direct Measurement

The first test is the direct measurement: 4,000 writes, 4,000 deletes, 1,000 joins, 1,000 leaves, both modes, same seed. Deletes come out the same, which is the control: the delete path saves no ring, so it should not move. Writes move by 6–7 milliseconds, and joins and leaves by around 20 — three times as much, because a membership change does three saves.

### 9. Test Two: Overlapping the Save

The second test attempts to improve performance. A rebalance already spends its time copying data; the temp file needs the ring, not the data, so write it during the migration and the only work left is the rename. Serially the 20 milliseconds is still there; with the overlap it is gone — per ring write, the parallel path lands within noise of the non-atomic one. It is atomic, not durable: a crash mid-save costs half the ring here and the whole ring in Swift, and making it durable means chunking, which is exactly the overhead we just removed.

### 10. What We Hand Over

So what do we hand over? Persist the ring after every half or every third of the migration, so a crash costs one segment instead of the whole rebalance. Port the overlapped save into swift-ring-builder — temp file before the migration, rename after — which we proved but did not ship. And keep the bench, so the next change to the save path can be priced instead of argued about. The bug was one line of file handling, the fix is four steps, and the interesting part was everything around it: what the guarantee means, where it stops, and what it costs to keep.
