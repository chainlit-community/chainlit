import { z } from 'zod/v3';

// `zod/v3` names the zod 3 API explicitly: zod 4 ignores
// `invalid_type_error` and has no `error.errors`.
export default function ZodV3() {
  const schema = z.object({
    a: z.number({ invalid_type_error: 'not a number' })
  });
  const result = schema.safeParse({ a: 'x' });

  return (
    <div id="zod-v3">
      errors: {result.error.errors.length}, message:{' '}
      {result.error.errors[0].message}
    </div>
  );
}
