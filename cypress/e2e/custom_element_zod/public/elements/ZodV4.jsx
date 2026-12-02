import { z } from 'zod/v4';

// `zod/v4` opts in to zod 4: top-level z.email() and the `invalid_format`
// issue code do not exist in zod 3.
export default function ZodV4() {
  const valid = z.email().safeParse('ada@example.com').success;
  const invalid = z.email().safeParse('not-an-email');

  return (
    <div id="zod-v4">
      valid: {String(valid)}, code: {invalid.error.issues[0].code}
    </div>
  );
}
