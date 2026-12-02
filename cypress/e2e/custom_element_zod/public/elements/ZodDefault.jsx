import { z } from 'zod';

// `zod` keeps the zod 3 API that custom elements have always had:
// `invalid_type_error` and `error.errors` do not exist in zod 4.
export default function ZodDefault() {
  const schema = z.object({
    a: z.number({ invalid_type_error: 'not a number' })
  });
  const result = schema.safeParse({ a: 'x' });

  return (
    <div id="zod-default">
      errors: {result.error.errors.length}, message:{' '}
      {result.error.errors[0].message}
    </div>
  );
}
