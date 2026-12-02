import { describe, expect, it, vi } from 'vitest';
import { fireEvent, screen } from '@testing-library/react';
import { FeatureShowcase } from './FeatureShowcase';
import { renderAt } from '../../test/render';
vi.mock('../../services/api', () => ({ voiceApi: { resolveAudioUrl: (url: string) => url, synthesize: vi.fn(), getDemoAudio: vi.fn() } }));
describe('FeatureShowcase regional language demos', () => {
  it('switches to Bengali and preserves payment identifiers', () => {
    renderAt(<FeatureShowcase />, { url: '/', path: '/' });
    fireEvent.change(screen.getByRole('combobox', { name: 'WhatsApp demo language' }), { target: { value: 'bengali' } });
    expect(screen.getByText(/\u09a8\u09ae\u09b8\u09cd\u0995\u09be\u09b0 \u09b0\u09be\u09b9\u09c1\u09b2/)).toBeInTheDocument();
    expect(screen.getByText('LN1001')).toBeInTheDocument();
    expect(screen.getByText(/8,500/)).toBeInTheDocument();
  });
  it('shows the missing voice state for text-only Tamil', () => {
    renderAt(<FeatureShowcase />, { url: '/', path: '/' });
    fireEvent.change(screen.getByRole('combobox', { name: 'Voice preview language' }), { target: { value: 'tamil' } });
    expect(screen.getByText('Voice preview unavailable')).toBeInTheDocument();
    expect(screen.getByText(/Transcript available; matching audio is not configured/)).toBeInTheDocument();
  });
  it('keeps borrower input local and confirms amounts before promise logging', () => {
    renderAt(<FeatureShowcase />, { url: '/', path: '/' });
    fireEvent.change(screen.getByRole('textbox', { name: 'Type a sample borrower reply' }), { target: { value: '\u0ba8\u0bbe\u0ba9\u0bcd ₹5000 \u0b9a\u0bc6\u0bb2\u0bc1\u0ba4\u0bcd\u0ba4\u0bc1\u0bb5\u0bc7\u0ba9\u0bcd' } });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    expect(screen.getByRole('status')).toHaveTextContent(/confirm the date or amount/i);
  });
});
