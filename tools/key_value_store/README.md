# Key-Value Store

Remember values between workflow runs.

A workflow run starts from nothing: it cannot tell whether an earlier run already handled the same event. This plugin gives the apps of a workspace a small store to remember that in. It needs no database and no credentials.

## Tools

- **Get Value**: returns `value`, and `found`, which tells an empty value from a missing one.
- **Set Value**: stores a text and returns what was there before, as `previous` and `found`. With `Only If Absent`, a value that is already there is kept, and `written` tells whether this run was the first.
- **Delete Value**: forgets a key.

## Usage

To handle each event once, start the workflow with `Set Value`, with the event's ID in `Key` and `Only If Absent` on. Follow it with an If-Else node that goes on only if `written` is true.

Good to know:

- All apps of the workspace share the keys. Start yours with a prefix, such as `my-app/`.
- Values are text of up to 1 MB, and the store holds up to 100 MB for each workspace. Use JSON for anything with structure.
- Values stay until they are deleted. There is no expiry and no way to list the keys.
- `Only If Absent` reads first and writes then. Two runs at the very same moment can both be told that they were the first, so do not rely on it as a lock.

This plugin requires Dify 1.7.1 or later.
