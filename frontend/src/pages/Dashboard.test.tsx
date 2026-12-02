import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, screen, within } from '@testing-library/react';
import { DashboardPage } from './Dashboard';
import { getFirstName, getGreetingForDate } from '../lib/greeting';
import { installFakeApi, installUnreachableApi } from '../test/fakeApi';
import { analytics, customerList, summary } from '../test/fixtures';
import { renderAt } from '../test/render';

const topCustomers = customerList([summary(395476, 98.13), summary(428030, 97.97)], 61503, 1, 10);

describe('Dashboard', () => {
  it('renders summary cards, charts, and the top-risk table from the API', async () => {
    const calls = installFakeApi({
      'GET /api/analytics': { body: analytics },
      'GET /api/customers': { body: topCustomers },
    });
    renderAt(<DashboardPage />, { url: '/', path: '/' });

    expect(await screen.findByText('61,503')).toBeInTheDocument();
    for (const value of ['12,646', '28,392', '20,465', '8.52%', '30,946', '11,802,525.30', '9,523']) {
      expect(screen.getAllByText(value).length).toBeGreaterThan(0);
    }
    expect(screen.getByText('Risk Score Overview')).toBeInTheDocument();
    expect(screen.getByText('Late Payment Rate Distribution')).toBeInTheDocument();
    expect(document.querySelectorAll('.recharts-bar-rectangle').length).toBeGreaterThan(0);

    const table = await screen.findByRole('table');
    expect(screen.getByText('Core Autonomous Recovery & Outreach')).toBeInTheDocument();
    expect(screen.getByText('Email Reminder Automation')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /open email automation/i })).toBeInTheDocument();
    expect(screen.getByText('WhatsApp Outreach')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /open whatsapp outreach/i })).toBeInTheDocument();
    expect(within(table).getByText('395476')).toBeInTheDocument();
    expect(calls.find((c) => c.path === '/api/customers')?.params.get('sort_by')).toBe('risk_score');
    expect(screen.getByText(/should not be treated as a final lending decision/)).toBeInTheDocument();
  });

  it('offers a table view for charts', async () => {
    installFakeApi({ 'GET /api/analytics': { body: analytics }, 'GET /api/customers': { body: topCustomers } });
    renderAt(<DashboardPage />, { url: '/', path: '/' });
    await screen.findByText('Risk Score Overview');

    const [tableButton] = screen.getAllByRole('button', { name: 'Table' });
    tableButton.click();
    expect(await screen.findByText('11,339')).toBeInTheDocument(); // 20-30 histogram bin
  });

  it('shows a clear error when the backend is down', async () => {
    installUnreachableApi();
    renderAt(<DashboardPage />, { url: '/', path: '/' });
    expect(await screen.findByText('Backend unavailable')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /try again/i })).toBeInTheDocument();
  });

  describe('time-based welcome greeting', () => {
    afterEach(() => {
      vi.useRealTimers();
    });

    it.each([
      ['2026-12-02T05:00:00', 'Good Morning, Priya!'],
      ['2026-12-02T11:59:00', 'Good Morning, Priya!'],
      ['2026-12-02T12:00:00', 'Good Afternoon, Priya!'],
      ['2026-12-02T16:59:00', 'Good Afternoon, Priya!'],
      ['2026-12-02T17:00:00', 'Good Evening, Priya!'],
      ['2026-12-02T20:59:00', 'Good Evening, Priya!'],
      ['2026-12-02T21:00:00', 'Hello, Priya!'],
      ['2026-12-02T04:59:00', 'Hello, Priya!'],
    ])('shows expected greeting at %s', async (isoLocal, expectedHeading) => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      vi.setSystemTime(new Date(isoLocal));
      installFakeApi({ 'GET /api/analytics': { body: analytics }, 'GET /api/customers': { body: topCustomers } });

      renderAt(<DashboardPage />, { url: '/', path: '/' });
      const heading = await screen.findByRole('heading', { level: 1 });
      expect(heading).toHaveTextContent(expectedHeading);
      expect(heading).toHaveTextContent('👋');
    });

    it('switches from Good Morning to Good Afternoon at 12:00 PM without a page refresh', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      vi.setSystemTime(new Date('2026-12-02T11:59:50'));
      installFakeApi({ 'GET /api/analytics': { body: analytics }, 'GET /api/customers': { body: topCustomers } });

      renderAt(<DashboardPage />, { url: '/', path: '/' });
      expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('Good Morning, Priya!');

      await act(async () => {
        vi.advanceTimersByTime(10_000);
      });
      expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Good Afternoon, Priya!');
    });

    it('rechecks the time when the user returns to the tab', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      vi.setSystemTime(new Date('2026-12-02T11:30:00'));
      installFakeApi({ 'GET /api/analytics': { body: analytics }, 'GET /api/customers': { body: topCustomers } });

      renderAt(<DashboardPage />, { url: '/', path: '/' });
      expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('Good Morning, Priya!');

      vi.setSystemTime(new Date('2026-12-02T18:15:00'));
      Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true });
      await act(async () => {
        document.dispatchEvent(new Event('visibilitychange'));
      });
      expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Good Evening, Priya!');
    });

    it('supports a configured IANA timezone and first-name extraction', () => {
      const utcInstant = new Date('2026-12-02T06:30:00Z');
      expect(getGreetingForDate(utcInstant, 'Asia/Kolkata')).toBe('Good Afternoon');
      expect(getGreetingForDate(utcInstant, 'America/New_York')).toBe('Hello');
      expect(getFirstName('Priya Parihar')).toBe('Priya');
    });
  });
});
