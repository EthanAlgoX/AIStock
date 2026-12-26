import { describe, expect, it } from 'vitest';
import { extractErrorPayloadText, getParsedApiError } from '../error';

describe('FastAPI validation feedback', () => {
  it('reports the field and message without raw JSON or submitted values', () => {
    const data = {
      message: 'Validation failed',
      detail: [{ loc: ['body', 'intervalDays'], msg: 'Enter a positive integer', input: 'draft value', type: 'greater_than_equal' }],
    };
    const { message } = getParsedApiError({ response: { status: 422, data } });
    expect(message).toBe('body.intervalDays: Enter a positive integer');
  });

  it('retains a server message when the detail array is empty', () => {
    expect(extractErrorPayloadText({ message: 'Select an account', detail: [] })).toBe('Select an account');
  });
});
