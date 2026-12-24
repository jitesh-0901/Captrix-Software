import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, cleanup, fireEvent } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import React from 'react';
import { AdminPage } from '../pages/AdminPage';
import { Sidebar } from '../components/Sidebar';

const mockOverview = {
  summary: {
    total_users: 4,
    active_users: 3,
    inactive_users: 1,
    admin_users: 2,
    role_breakdown: { ADMIN: 2, PARTNER: 1, MANAGER: 1 },
    total_companies: 6,
    total_engagements: 8,
    finalized_engagements: 2,
    total_processing_runs: 14,
    completed_runs: 11,
    failed_runs: 1,
    total_documents: 32,
    total_workpapers: 26,
    approved_workpapers: 19,
    total_exceptions: 10,
    open_exceptions: 3,
    total_audit_logs: 45,
  },
  available_roles: [
    { value: 'ADMIN', label: 'System Administrator' },
    { value: 'PARTNER', label: 'Engagement Partner' },
    { value: 'MANAGER', label: 'Audit Manager' },
  ],
  users: [
    {
      id: 1,
      username: 'captrix_admin',
      full_name: 'Captrix Admin',
      first_name: 'Captrix',
      last_name: 'Admin',
      email: 'admin@captrix.local',
      role: 'ADMIN',
      role_display: 'System Administrator',
      membership_number: '',
      firm_name: 'Captrix HQ',
      is_active: true,
      is_staff: true,
      is_superuser: true,
      is_admin: true,
      date_joined: '2026-12-01T10:00:00Z',
      last_login: '2026-12-09T12:00:00Z',
      last_activity_at: '2026-12-09T12:30:00Z',
      activity: {
        companies_created: 3,
        runs_initiated: 9,
        engagements_assigned: 4,
        engagements_finalized: 1,
        workpapers_prepared: 13,
        workpapers_reviewed: 5,
        audit_log_events: 20,
        total_actions: 51,
      },
      recent_runs: [
        {
          run_id: 'RUN-20261209-001',
          company_name: 'BLUEORBIT DIGITAL SERVICES PVT. LTD.',
          status: 'COMPLETED',
          started_at: '2026-12-09T08:11:52Z',
        },
      ],
      recent_actions: [
        {
          id: 101,
          action: 'USER_LOGIN',
          entity_type: 'Session',
          entity_id: '1',
          details: { username: 'captrix_admin' },
          timestamp: '2026-12-09T12:00:00Z',
        },
      ],
    },
  ],
  recent_runs: [
    {
      id: 34,
      run_id: 'RUN-20261209-001',
      company_name: 'BLUEORBIT DIGITAL SERVICES PVT. LTD.',
      engagement_id: 23,
      engagement_title: 'Statutory Audit FY 2025-26',
      initiated_by: 'captrix_admin',
      status: 'COMPLETED',
      current_stage: 'COMPLETED',
      progress_percent: 100,
      document_count: 1,
      started_at: '2026-12-09T08:11:52Z',
      completed_at: '2026-12-09T08:11:56Z',
    },
  ],
  recent_activity: [
    {
      id: 101,
      user_id: 1,
      user_name: 'captrix_admin',
      user_role: 'ADMIN',
      action: 'USER_LOGIN',
      entity_type: 'Session',
      entity_id: '1',
      details: { username: 'captrix_admin' },
      timestamp: '2026-12-09T12:00:00Z',
    },
  ],
};

describe('Admin Console & Navigation', () => {
  beforeEach(() => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation((input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes('/core/admin/overview/')) {
          return Promise.resolve({
            ok: true,
            json: () => Promise.resolve(mockOverview),
          });
        }
        return Promise.resolve({
          ok: true,
          json: () => Promise.resolve([]),
        });
      })
    );
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it('shows Admin Console in Sidebar only for admin/superuser users', () => {
    const { rerender } = render(
      <MemoryRouter>
        <Sidebar user={{ username: 'captrix_admin', is_admin: true }} />
      </MemoryRouter>
    );
    expect(screen.getByText('Admin Console')).toBeDefined();

    rerender(
      <MemoryRouter>
        <Sidebar user={{ username: 'manager_1', role: 'MANAGER', is_admin: false }} />
      </MemoryRouter>
    );
    expect(screen.queryByText('Admin Console')).toBeNull();
  });

  it('renders user counts, per-user software activity, runs, and audit logs on AdminPage', async () => {
    render(
      <MemoryRouter>
        <AdminPage currentUser={{ id: 1, username: 'captrix_admin', is_admin: true }} />
      </MemoryRouter>
    );

    expect(await screen.findByText('Captrix Admin')).toBeDefined();
    expect(screen.getByText('Total Users')).toBeDefined();
    expect(screen.getAllByText('4').length).toBeGreaterThan(0);
    expect(screen.getByText(/3 active · 1 inactive · 2 admin/)).toBeDefined();
    expect(screen.getByText(/32 files ingested · 11 completed/)).toBeDefined();

    // Expand user activity details
    fireEvent.click(screen.getByLabelText('Inspect activity for captrix_admin'));
    expect(await screen.findByText(/BLUEORBIT DIGITAL SERVICES PVT\. LTD\./)).toBeDefined();

    // Switch to Runs tab and Activity tab
    fireEvent.click(screen.getByText(/Recent Software Runs/));
    expect(await screen.findByText('RUN-20261209-001')).toBeDefined();

    fireEvent.click(screen.getByText(/User Actions & Audit Log/));
    expect(await screen.findByText('USER_LOGIN')).toBeDefined();
  });
});
