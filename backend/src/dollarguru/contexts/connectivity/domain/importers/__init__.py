"""Statement file parsers: the wire format of the `file` route (docs/specs/M1.2.md §3.3).

Pure: bytes in, a `ParseResult` out. No I/O, no clock (`as_of` is passed), no keys. The worker
runs them in a resource-limited child process (§3.10); the application layer turns their rows
into raw records with keyed external ids (§3.5).
"""
