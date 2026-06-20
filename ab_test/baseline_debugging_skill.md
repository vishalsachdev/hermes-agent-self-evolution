---
name: debugging-practices
description: General debugging practices for software development — common pitfalls, systematic approaches, and verification steps.
version: 1.0.0
---

# Debugging Practices

## Systematic Debugging Approach

1. **Reproduce the bug** — Confirm you can reliably trigger the issue before attempting fixes
2. **Isolate the cause** — Use binary search or git bisect to narrow down when the bug was introduced
3. **Read the error message** — Parse the full stack trace, not just the last line
4. **Check types** — Many bugs are type mismatches (numpy bool vs Python bool, str vs bytes, etc.)
5. **Verify assumptions** — Print/log intermediate values to confirm what you think is happening
6. **Fix one thing at a time** — Don't change multiple things simultaneously
7. **Test the fix** — Verify the fix works AND doesn't break existing behavior
8. **Document the root cause** — Leave a comment explaining why the bug existed

## Common Pitfalls

- Changing code without understanding the root cause
- Fixing symptoms instead of causes
- Not testing edge cases after a fix
- Assuming the error is where the error message points (it may be upstream)
- Forgetting to handle type coercion in mixed Python/C libraries (numpy, pandas)

## Verification Checklist

- [ ] Bug is reproducible
- [ ] Root cause identified
- [ ] Fix addresses root cause, not symptom
- [ ] Existing tests still pass
- [ ] New edge case test added
- [ ] No regression in related functionality
