import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Users,
  UserPlus,
  ShieldCheck,
  Activity,
  Briefcase,
  FileSpreadsheet,
  Search,
  RefreshCw,
  ChevronDown,
  ChevronUp,
  Clock,
  CheckCircle2,
  XCircle,
  AlertTriangle,
  History,
  X,
} from 'lucide-react';
import { Header } from '../components/Header';
import { api } from '../services/api';

interface AdminUserActivity {
  companies_created: number;
  runs_initiated: number;
  engagements_assigned: number;
  engagements_finalized: number;
  workpapers_prepared: number;
  workpapers_reviewed: number;
  audit_log_events: number;
  total_actions: number;
}

interface AdminUserRecord {
  id: number;
  username: string;
  full_name: string;
  first_name: string;
  last_name: string;
  email: string;
  role: string;
  role_display: string;
  membership_number: string;
  firm_name: string;
  is_active: boolean;
  is_staff: boolean;
  is_superuser: boolean;
  is_admin: boolean;
  date_joined: string | null;
  last_login: string | null;
  last_activity_at: string | null;
  activity: AdminUserActivity;
  recent_runs: Array<{
    run_id: string;
    company_name: string;
    status: string;
    started_at: string | null;
  }>;
  recent_actions: Array<{
    id: number;
    action: string;
    entity_type: string;
    entity_id: string;
    details: Record<string, any>;
    timestamp: string | null;
  }>;
}

interface AdminSummary {
  total_users: number;
  active_users: number;
  inactive_users: number;
  admin_users: number;
  role_breakdown: Record<string, number>;
  total_companies: number;
  total_engagements: number;
  finalized_engagements: number;
  total_processing_runs: number;
  completed_runs: number;
  failed_runs: number;
  total_documents: number;
  total_workpapers: number;
  approved_workpapers: number;
  total_exceptions: number;
  open_exceptions: number;
  total_audit_logs: number;
}

interface AdminOverviewResponse {
  summary: AdminSummary;
  available_roles: Array<{ value: string; label: string }>;
  users: AdminUserRecord[];
  recent_runs: Array<{
    id: number;
    run_id: string;
    company_name: string;
    engagement_id: number | null;
    engagement_title: string;
    initiated_by: string;
    status: string;
    current_stage: string;
    progress_percent: number;
    document_count: number;
    started_at: string | null;
    completed_at: string | null;
  }>;
  recent_activity: Array<{
    id: number;
    user_id: number | null;
    user_name: string;
    user_role: string;
    action: string;
    entity_type: string;
    entity_id: string;
    details: Record<string, any>;
    timestamp: string | null;
  }>;
}

type AdminPageProps = {
  currentUser?: {
    id?: number;
    username?: string;
    role?: string;
    is_admin?: boolean;
    is_superuser?: boolean;
    is_staff?: boolean;
  };
};

const formatDateTime = (iso: string | null | undefined) => {
  if (!iso) return 'Never';
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  return parsed.toLocaleString('en-IN', {
    day: '2-digit',
    month: 'short',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
};

const statusPillClass = (status: string) => {
  const upper = String(status || '').toUpperCase();
  if (upper === 'COMPLETED') return 'bg-emerald-50 text-emerald-700 border-emerald-200';
  if (upper === 'FAILED' || upper === 'BLOCKED') return 'bg-rose-50 text-rose-700 border-rose-200';
  if (upper === 'REVIEW_REQUIRED') return 'bg-amber-50 text-amber-700 border-amber-200';
  return 'bg-blue-50 text-blue-700 border-blue-200';
};

export const AdminPage: React.FC<AdminPageProps> = ({ currentUser }) => {
  const [overview, setOverview] = useState<AdminOverviewResponse | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [actionBanner, setActionBanner] = useState<{ text: string; isError?: boolean } | null>(null);

  const [activeTab, setActiveTab] = useState<'USERS' | 'RUNS' | 'ACTIVITY'>('USERS');
  const [searchQuery, setSearchQuery] = useState('');
  const [roleFilter, setRoleFilter] = useState('ALL');
  const [expandedUserId, setExpandedUserId] = useState<number | null>(null);
  const [savingUserId, setSavingUserId] = useState<number | null>(null);

  // Add User modal state
  const [showAddModal, setShowAddModal] = useState(false);
  const [isCreatingUser, setIsCreatingUser] = useState(false);
  const [newUserForm, setNewUserForm] = useState({
    username: '',
    password: '',
    first_name: '',
    last_name: '',
    email: '',
    role: 'MANAGER',
    firm_name: '',
    membership_number: '',
  });

  const isAdminSession = Boolean(
    currentUser?.is_admin ||
      currentUser?.is_superuser ||
      currentUser?.is_staff ||
      currentUser?.role?.toUpperCase() === 'ADMIN'
  );

  const loadOverview = useCallback(async () => {
    setIsLoading(true);
    setErrorMsg(null);
    try {
      const data = await api.getAdminOverview();
      setOverview(data);
    } catch (err: any) {
      setErrorMsg(err?.message || 'Unable to load admin overview.');
    } finally {
      setIsLoading(false);
    }
  }, []);

  useEffect(() => {
    if (isAdminSession) {
      loadOverview();
    } else {
      setIsLoading(false);
      setErrorMsg('Administrator privileges are required to access this page.');
    }
  }, [isAdminSession, loadOverview]);

  const filteredUsers = useMemo(() => {
    if (!overview) return [];
    const q = searchQuery.trim().toLowerCase();
    return overview.users.filter((u) => {
      if (roleFilter !== 'ALL' && u.role !== roleFilter) return false;
      if (!q) return true;
      return (
        u.username.toLowerCase().includes(q) ||
        u.full_name.toLowerCase().includes(q) ||
        u.email.toLowerCase().includes(q) ||
        u.firm_name.toLowerCase().includes(q) ||
        u.role_display.toLowerCase().includes(q)
      );
    });
  }, [overview, searchQuery, roleFilter]);

  const handleToggleActive = async (userRecord: AdminUserRecord) => {
    setSavingUserId(userRecord.id);
    setActionBanner(null);
    try {
      await api.updateAdminUser(userRecord.id, { is_active: !userRecord.is_active });
      setActionBanner({
        text: `${userRecord.username} marked as ${!userRecord.is_active ? 'Active' : 'Inactive'}.`,
      });
      await loadOverview();
    } catch (err: any) {
      setActionBanner({ text: err?.message || 'Failed to update user status.', isError: true });
    } finally {
      setSavingUserId(null);
    }
  };

  const handleRoleChange = async (userRecord: AdminUserRecord, newRole: string) => {
    if (newRole === userRecord.role) return;
    setSavingUserId(userRecord.id);
    setActionBanner(null);
    try {
      await api.updateAdminUser(userRecord.id, { role: newRole });
      setActionBanner({ text: `Updated ${userRecord.username} role to ${newRole}.` });
      await loadOverview();
    } catch (err: any) {
      setActionBanner({ text: err?.message || 'Failed to update user role.', isError: true });
    } finally {
      setSavingUserId(null);
    }
  };

  const handleCreateUser = async (e: React.FormEvent) => {
    e.preventDefault();
    setIsCreatingUser(true);
    setActionBanner(null);
    try {
      const created = await api.createAdminUser(newUserForm);
      setShowAddModal(false);
      setNewUserForm({
        username: '',
        password: '',
        first_name: '',
        last_name: '',
        email: '',
        role: 'MANAGER',
        firm_name: '',
        membership_number: '',
      });
      setActionBanner({ text: `Created user '${created.username}' cleanly.` });
      await loadOverview();
    } catch (err: any) {
      setActionBanner({ text: err?.message || 'Failed to create user.', isError: true });
    } finally {
      setIsCreatingUser(false);
    }
  };

  const summary = overview?.summary;
  const rolesList = overview?.available_roles || [];

  return (
    <div className="min-h-screen bg-slate-50/70">
      <Header
        title="Admin Console & User Activity"
        subtitle="System-wide directory of registered users, role permissions, client engagements, processing runs, and audit trail actions"
      />

      <main className="p-8 max-w-7xl mx-auto space-y-6">
        {actionBanner && (
          <div
            className={`px-4 py-3 rounded-2xl border text-xs font-semibold flex items-center justify-between ${
              actionBanner.isError
                ? 'bg-rose-50 border-rose-200 text-rose-800'
                : 'bg-emerald-50 border-emerald-200 text-emerald-800'
            }`}
          >
            <span>{actionBanner.text}</span>
            <button
              type="button"
              onClick={() => setActionBanner(null)}
              className="p-1 hover:opacity-70 cursor-pointer"
              aria-label="Dismiss notification"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
        )}

        {errorMsg ? (
          <div className="bg-rose-50 border border-rose-200 rounded-2xl p-6 text-rose-800 flex items-start gap-3">
            <AlertTriangle className="w-5 h-5 text-rose-600 shrink-0 mt-0.5" />
            <div>
              <h2 className="text-sm font-bold">Access Restricted</h2>
              <p className="text-xs mt-1">{errorMsg}</p>
            </div>
          </div>
        ) : isLoading && !overview ? (
          <div className="bg-white rounded-2xl border border-slate-200 p-12 text-center text-sm text-slate-500">
            Loading Captrix Admin Console...
          </div>
        ) : (
          <>
            {/* Top Summary Cards */}
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
              <div className="bg-white rounded-2xl border border-slate-200 p-5 shadow-xs">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-semibold text-slate-500">Total Users</span>
                  <div className="w-8 h-8 rounded-xl bg-blue-50 text-blue-600 flex items-center justify-center">
                    <Users className="w-4 h-4" />
                  </div>
                </div>
                <div className="mt-2 text-2xl font-bold text-slate-900">{summary?.total_users ?? 0}</div>
                <div className="mt-1 text-[11px] text-slate-500">
                  {summary?.active_users ?? 0} active · {summary?.inactive_users ?? 0} inactive ·{' '}
                  {summary?.admin_users ?? 0} admin
                </div>
              </div>

              <div className="bg-white rounded-2xl border border-slate-200 p-5 shadow-xs">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-semibold text-slate-500">Clients & Audits</span>
                  <div className="w-8 h-8 rounded-xl bg-indigo-50 text-indigo-600 flex items-center justify-center">
                    <Briefcase className="w-4 h-4" />
                  </div>
                </div>
                <div className="mt-2 text-2xl font-bold text-slate-900">{summary?.total_companies ?? 0}</div>
                <div className="mt-1 text-[11px] text-slate-500">
                  {summary?.total_engagements ?? 0} engagements · {summary?.finalized_engagements ?? 0} finalized
                </div>
              </div>

              <div className="bg-white rounded-2xl border border-slate-200 p-5 shadow-xs">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-semibold text-slate-500">Software Runs & Files</span>
                  <div className="w-8 h-8 rounded-xl bg-emerald-50 text-emerald-600 flex items-center justify-center">
                    <FileSpreadsheet className="w-4 h-4" />
                  </div>
                </div>
                <div className="mt-2 text-2xl font-bold text-slate-900">{summary?.total_processing_runs ?? 0}</div>
                <div className="mt-1 text-[11px] text-slate-500">
                  {summary?.total_documents ?? 0} files ingested · {summary?.completed_runs ?? 0} completed
                </div>
              </div>

              <div className="bg-white rounded-2xl border border-slate-200 p-5 shadow-xs">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-semibold text-slate-500">Workpapers & Logs</span>
                  <div className="w-8 h-8 rounded-xl bg-amber-50 text-amber-600 flex items-center justify-center">
                    <Activity className="w-4 h-4" />
                  </div>
                </div>
                <div className="mt-2 text-2xl font-bold text-slate-900">{summary?.total_audit_logs ?? 0}</div>
                <div className="mt-1 text-[11px] text-slate-500">
                  {summary?.approved_workpapers ?? 0}/{summary?.total_workpapers ?? 0} approved WPs ·{' '}
                  {summary?.open_exceptions ?? 0} open findings
                </div>
              </div>
            </div>

            {/* Role Breakdown Pills & Action Bar */}
            <div className="bg-white rounded-2xl border border-slate-200 p-4 flex flex-col lg:flex-row lg:items-center lg:justify-between gap-4">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-[11px] font-bold uppercase tracking-wider text-slate-500 mr-1">
                  Role Breakdown:
                </span>
                {Object.entries(summary?.role_breakdown || {}).map(([roleKey, count]) => (
                  <span
                    key={roleKey}
                    className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-semibold bg-slate-100 text-slate-700 border border-slate-200"
                  >
                    <span>{roleKey}</span>
                    <span className="px-1.5 py-0.2 rounded-full bg-white text-slate-900 text-[10px] font-bold">
                      {count}
                    </span>
                  </span>
                ))}
              </div>

              <div className="flex items-center gap-2.5">
                <button
                  type="button"
                  onClick={loadOverview}
                  disabled={isLoading}
                  className="px-3 py-2 rounded-xl border border-slate-200 bg-white hover:bg-slate-50 text-xs font-semibold text-slate-700 flex items-center gap-1.5 cursor-pointer"
                >
                  <RefreshCw className={`w-3.5 h-3.5 ${isLoading ? 'animate-spin' : ''}`} />
                  Refresh
                </button>
                <button
                  type="button"
                  onClick={() => setShowAddModal(true)}
                  className="px-3.5 py-2 rounded-xl bg-blue-700 hover:bg-blue-800 text-white text-xs font-semibold flex items-center gap-1.5 shadow-xs cursor-pointer"
                >
                  <UserPlus className="w-3.5 h-3.5" />
                  Add User
                </button>
              </div>
            </div>

            {/* Section Tabs */}
            <div className="flex items-center gap-2 border-b border-slate-200">
              <button
                type="button"
                onClick={() => setActiveTab('USERS')}
                className={`px-4 py-2.5 text-xs font-bold border-b-2 transition cursor-pointer flex items-center gap-1.5 ${
                  activeTab === 'USERS'
                    ? 'border-blue-600 text-blue-700'
                    : 'border-transparent text-slate-500 hover:text-slate-800'
                }`}
              >
                <Users className="w-4 h-4" />
                Users & Individual Activity ({overview?.users.length ?? 0})
              </button>
              <button
                type="button"
                onClick={() => setActiveTab('RUNS')}
                className={`px-4 py-2.5 text-xs font-bold border-b-2 transition cursor-pointer flex items-center gap-1.5 ${
                  activeTab === 'RUNS'
                    ? 'border-blue-600 text-blue-700'
                    : 'border-transparent text-slate-500 hover:text-slate-800'
                }`}
              >
                <History className="w-4 h-4" />
                Recent Software Runs ({overview?.recent_runs.length ?? 0})
              </button>
              <button
                type="button"
                onClick={() => setActiveTab('ACTIVITY')}
                className={`px-4 py-2.5 text-xs font-bold border-b-2 transition cursor-pointer flex items-center gap-1.5 ${
                  activeTab === 'ACTIVITY'
                    ? 'border-blue-600 text-blue-700'
                    : 'border-transparent text-slate-500 hover:text-slate-800'
                }`}
              >
                <ShieldCheck className="w-4 h-4" />
                User Actions & Audit Log ({overview?.recent_activity.length ?? 0})
              </button>
            </div>

            {/* TAB 1: USERS & ACTIVITY */}
            {activeTab === 'USERS' && (
              <div className="space-y-4">
                <div className="flex flex-col sm:flex-row gap-3">
                  <div className="relative flex-1">
                    <Search className="w-4 h-4 text-slate-400 absolute left-3.5 top-1/2 -translate-y-1/2" />
                    <input
                      type="text"
                      value={searchQuery}
                      onChange={(e) => setSearchQuery(e.target.value)}
                      placeholder="Search users by name, username, email, or firm..."
                      className="w-full pl-10 pr-4 py-2 rounded-xl border border-slate-200 bg-white text-xs text-slate-800"
                    />
                  </div>
                  <select
                    value={roleFilter}
                    onChange={(e) => setRoleFilter(e.target.value)}
                    aria-label="Filter users by role"
                    className="px-3 py-2 rounded-xl border border-slate-200 bg-white text-xs text-slate-700 font-medium"
                  >
                    <option value="ALL">All Roles</option>
                    {rolesList.map((r) => (
                      <option key={r.value} value={r.value}>
                        {r.label}
                      </option>
                    ))}
                  </select>
                </div>

                <div className="bg-white rounded-2xl border border-slate-200 overflow-x-auto shadow-xs">
                  <table className="w-full text-left border-collapse">
                    <thead>
                      <tr className="border-b border-slate-200 bg-slate-50/70 text-[11px] font-bold uppercase tracking-wider text-slate-500">
                        <th className="py-3 px-4">User Details</th>
                        <th className="py-3 px-4">Role & Firm</th>
                        <th className="py-3 px-4 text-center">Runs</th>
                        <th className="py-3 px-4 text-center">Clients</th>
                        <th className="py-3 px-4 text-center">Engagements</th>
                        <th className="py-3 px-4 text-center">Workpapers (Prep/Rev)</th>
                        <th className="py-3 px-4">Last Activity</th>
                        <th className="py-3 px-4 text-right">Manage</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100 text-xs">
                      {filteredUsers.map((u) => {
                        const isExpanded = expandedUserId === u.id;
                        const isSelf = currentUser?.id === u.id || currentUser?.username === u.username;
                        return (
                          <React.Fragment key={u.id}>
                            <tr className="hover:bg-slate-50/60 transition-colors">
                              <td className="py-3.5 px-4">
                                <div className="flex items-center gap-2.5">
                                  <div className="w-8 h-8 rounded-xl bg-slate-900 text-white text-xs font-bold flex items-center justify-center shrink-0">
                                    {(u.full_name || u.username).slice(0, 2).toUpperCase()}
                                  </div>
                                  <div>
                                    <div className="font-bold text-slate-900 flex items-center gap-1.5">
                                      <span>{u.full_name}</span>
                                      {u.is_superuser && (
                                        <span className="text-[9px] px-1.5 py-0.5 rounded bg-purple-50 text-purple-700 border border-purple-200 font-bold">
                                          SUPERUSER
                                        </span>
                                      )}
                                      {isSelf && (
                                        <span className="text-[9px] px-1.5 py-0.5 rounded bg-blue-50 text-blue-700 border border-blue-200 font-bold">
                                          YOU
                                        </span>
                                      )}
                                    </div>
                                    <div className="text-[11px] text-slate-500">
                                      @{u.username}
                                      {u.email ? ` · ${u.email}` : ''}
                                    </div>
                                  </div>
                                </div>
                              </td>
                              <td className="py-3.5 px-4">
                                <div className="font-semibold text-slate-800">{u.role_display}</div>
                                <div className="text-[11px] text-slate-500">
                                  {u.firm_name || 'No firm assigned'}
                                  {u.membership_number ? ` · ICAI #${u.membership_number}` : ''}
                                </div>
                              </td>
                              <td className="py-3.5 px-4 text-center font-bold text-slate-900">
                                {u.activity.runs_initiated}
                              </td>
                              <td className="py-3.5 px-4 text-center font-semibold text-slate-700">
                                {u.activity.companies_created}
                              </td>
                              <td className="py-3.5 px-4 text-center font-semibold text-slate-700">
                                {u.activity.engagements_assigned}
                                {u.activity.engagements_finalized > 0 && (
                                  <span className="block text-[10px] text-emerald-700">
                                    {u.activity.engagements_finalized} finalized
                                  </span>
                                )}
                              </td>
                              <td className="py-3.5 px-4 text-center text-slate-700 font-medium">
                                {u.activity.workpapers_prepared} / {u.activity.workpapers_reviewed}
                              </td>
                              <td className="py-3.5 px-4">
                                <div className="text-[11px] text-slate-700 flex items-center gap-1">
                                  <Clock className="w-3 h-3 text-slate-400" />
                                  {formatDateTime(u.last_activity_at || u.last_login)}
                                </div>
                                <div className="text-[10px] text-slate-400">
                                  {u.activity.total_actions} total actions
                                </div>
                              </td>
                              <td className="py-3.5 px-4 text-right">
                                <div className="inline-flex items-center gap-1.5">
                                  <select
                                    aria-label={`Role for ${u.username}`}
                                    value={u.role === 'UNASSIGNED' ? '' : u.role}
                                    disabled={savingUserId === u.id}
                                    onChange={(e) => handleRoleChange(u, e.target.value)}
                                    className="px-2 py-1 rounded-lg border border-slate-200 bg-white text-[11px] text-slate-700"
                                  >
                                    {u.role === 'UNASSIGNED' && <option value="">Unassigned</option>}
                                    {rolesList.map((r) => (
                                      <option key={r.value} value={r.value}>
                                        {r.value}
                                      </option>
                                    ))}
                                  </select>
                                  <button
                                    type="button"
                                    disabled={savingUserId === u.id || isSelf}
                                    onClick={() => handleToggleActive(u)}
                                    title={isSelf ? 'Cannot deactivate your own account' : 'Toggle active status'}
                                    className={`px-2 py-1 rounded-lg text-[10px] font-bold border cursor-pointer disabled:opacity-40 ${
                                      u.is_active
                                        ? 'bg-emerald-50 text-emerald-700 border-emerald-200 hover:bg-emerald-100'
                                        : 'bg-rose-50 text-rose-700 border-rose-200 hover:bg-rose-100'
                                    }`}
                                  >
                                    {u.is_active ? 'Active' : 'Inactive'}
                                  </button>
                                  <button
                                    type="button"
                                    onClick={() => setExpandedUserId(isExpanded ? null : u.id)}
                                    className="p-1 rounded-lg border border-slate-200 hover:bg-slate-100 text-slate-600 cursor-pointer"
                                    aria-label={`Inspect activity for ${u.username}`}
                                  >
                                    {isExpanded ? <ChevronUp className="w-3.5 h-3.5" /> : <ChevronDown className="w-3.5 h-3.5" />}
                                  </button>
                                </div>
                              </td>
                            </tr>

                            {isExpanded && (
                              <tr className="bg-slate-50/80">
                                <td colSpan={8} className="px-6 py-4">
                                  <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                                    <div className="bg-white rounded-xl border border-slate-200 p-3.5">
                                      <div className="text-[11px] font-bold uppercase text-slate-500 mb-2">
                                        Recent Uploads / Runs by @{u.username}
                                      </div>
                                      {u.recent_runs.length === 0 ? (
                                        <p className="text-xs text-slate-400">No software runs initiated yet.</p>
                                      ) : (
                                        <ul className="space-y-1.5 text-xs">
                                          {u.recent_runs.map((r) => (
                                            <li key={r.run_id} className="flex items-center justify-between gap-2">
                                              <span className="font-medium text-slate-800 truncate">
                                                {r.company_name} ({r.run_id})
                                              </span>
                                              <span className={`px-2 py-0.5 rounded-full text-[10px] border font-semibold ${statusPillClass(r.status)}`}>
                                                {r.status}
                                              </span>
                                            </li>
                                          ))}
                                        </ul>
                                      )}
                                    </div>

                                    <div className="bg-white rounded-xl border border-slate-200 p-3.5">
                                      <div className="text-[11px] font-bold uppercase text-slate-500 mb-2">
                                        Recent Audit Actions by @{u.username}
                                      </div>
                                      {u.recent_actions.length === 0 ? (
                                        <p className="text-xs text-slate-400">No audit log events recorded yet.</p>
                                      ) : (
                                        <ul className="space-y-1.5 text-xs">
                                          {u.recent_actions.map((act) => (
                                            <li key={act.id} className="flex items-center justify-between gap-2">
                                              <span className="text-slate-800">
                                                <strong className="font-semibold">{act.action}</strong> on {act.entity_type}
                                                {act.entity_id ? ` #${act.entity_id}` : ''}
                                              </span>
                                              <span className="text-[10px] text-slate-400 shrink-0">
                                                {formatDateTime(act.timestamp)}
                                              </span>
                                            </li>
                                          ))}
                                        </ul>
                                      )}
                                    </div>
                                  </div>
                                </td>
                              </tr>
                            )}
                          </React.Fragment>
                        );
                      })}
                      {filteredUsers.length === 0 && (
                        <tr>
                          <td colSpan={8} className="py-8 text-center text-xs text-slate-500">
                            No users match your search filter.
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            )}

            {/* TAB 2: RECENT SOFTWARE RUNS */}
            {activeTab === 'RUNS' && (
              <div className="bg-white rounded-2xl border border-slate-200 overflow-x-auto shadow-xs">
                <table className="w-full text-left border-collapse">
                  <thead>
                    <tr className="border-b border-slate-200 bg-slate-50/70 text-[11px] font-bold uppercase tracking-wider text-slate-500">
                      <th className="py-3 px-4">Run ID</th>
                      <th className="py-3 px-4">Client / Engagement</th>
                      <th className="py-3 px-4">Run By User</th>
                      <th className="py-3 px-4 text-center">Files</th>
                      <th className="py-3 px-4">Stage & Status</th>
                      <th className="py-3 px-4">Started</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100 text-xs">
                    {(overview?.recent_runs || []).map((run) => (
                      <tr key={run.id} className="hover:bg-slate-50/60">
                        <td className="py-3 px-4 font-mono text-[11px] font-semibold text-slate-700">{run.run_id}</td>
                        <td className="py-3 px-4">
                          <div className="font-bold text-slate-900">{run.company_name}</div>
                          <div className="text-[11px] text-slate-500">{run.engagement_title}</div>
                        </td>
                        <td className="py-3 px-4 font-medium text-slate-800">@{run.initiated_by}</td>
                        <td className="py-3 px-4 text-center font-semibold text-slate-700">{run.document_count}</td>
                        <td className="py-3 px-4">
                          <span className={`inline-flex px-2 py-0.5 rounded-full text-[10px] font-semibold border ${statusPillClass(run.status)}`}>
                            {run.status} ({run.progress_percent}%)
                          </span>
                        </td>
                        <td className="py-3 px-4 text-[11px] text-slate-500">{formatDateTime(run.started_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            {/* TAB 3: AUDIT LOG ACTIVITY */}
            {activeTab === 'ACTIVITY' && (
              <div className="bg-white rounded-2xl border border-slate-200 overflow-x-auto shadow-xs">
                <table className="w-full text-left border-collapse">
                  <thead>
                    <tr className="border-b border-slate-200 bg-slate-50/70 text-[11px] font-bold uppercase tracking-wider text-slate-500">
                      <th className="py-3 px-4">Time</th>
                      <th className="py-3 px-4">User</th>
                      <th className="py-3 px-4">Action</th>
                      <th className="py-3 px-4">Target</th>
                      <th className="py-3 px-4">Details</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100 text-xs">
                    {(overview?.recent_activity || []).map((log) => (
                      <tr key={log.id} className="hover:bg-slate-50/60">
                        <td className="py-3 px-4 text-[11px] text-slate-500 whitespace-nowrap">
                          {formatDateTime(log.timestamp)}
                        </td>
                        <td className="py-3 px-4">
                          <span className="font-semibold text-slate-900">@{log.user_name}</span>
                          <span className="ml-1.5 text-[10px] px-1.5 py-0.5 rounded bg-slate-100 text-slate-600">
                            {log.user_role}
                          </span>
                        </td>
                        <td className="py-3 px-4 font-semibold text-blue-700">{log.action}</td>
                        <td className="py-3 px-4 text-slate-700">
                          {log.entity_type} {log.entity_id ? `#${log.entity_id}` : ''}
                        </td>
                        <td className="py-3 px-4 text-[11px] text-slate-500 font-mono">
                          {log.details && Object.keys(log.details).length > 0 ? JSON.stringify(log.details) : '—'}
                        </td>
                      </tr>
                    ))}
                    {(overview?.recent_activity || []).length === 0 && (
                      <tr>
                        <td colSpan={5} className="py-8 text-center text-xs text-slate-500">
                          No user activity events recorded yet. Actions like logins, uploads, and exception resolutions will appear here.
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            )}
          </>
        )}
      </main>

      {/* Add User Modal */}
      {showAddModal && (
        <div className="fixed inset-0 z-50 bg-slate-900/50 backdrop-blur-xs flex items-center justify-center p-4">
          <div className="bg-white rounded-2xl border border-slate-200 max-w-md w-full p-6 shadow-2xl space-y-4">
            <div className="flex items-center justify-between">
              <h3 className="text-base font-bold text-slate-900">Create New Captrix User</h3>
              <button
                type="button"
                onClick={() => setShowAddModal(false)}
                className="p-1 text-slate-400 hover:text-slate-700 cursor-pointer"
                aria-label="Close modal"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <form onSubmit={handleCreateUser} className="space-y-3 text-xs">
              <div className="grid grid-cols-2 gap-3">
                <label className="block font-medium text-slate-700">
                  First Name
                  <input
                    className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
                    value={newUserForm.first_name}
                    onChange={(e) => setNewUserForm({ ...newUserForm, first_name: e.target.value })}
                  />
                </label>
                <label className="block font-medium text-slate-700">
                  Last Name
                  <input
                    className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
                    value={newUserForm.last_name}
                    onChange={(e) => setNewUserForm({ ...newUserForm, last_name: e.target.value })}
                  />
                </label>
              </div>
              <label className="block font-medium text-slate-700">
                Username *
                <input
                  required
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
                  value={newUserForm.username}
                  onChange={(e) => setNewUserForm({ ...newUserForm, username: e.target.value })}
                />
              </label>
              <label className="block font-medium text-slate-700">
                Password (min 8 chars) *
                <input
                  required
                  type="password"
                  minLength={8}
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
                  value={newUserForm.password}
                  onChange={(e) => setNewUserForm({ ...newUserForm, password: e.target.value })}
                />
              </label>
              <label className="block font-medium text-slate-700">
                Email
                <input
                  type="email"
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
                  value={newUserForm.email}
                  onChange={(e) => setNewUserForm({ ...newUserForm, email: e.target.value })}
                />
              </label>
              <div className="grid grid-cols-2 gap-3">
                <label className="block font-medium text-slate-700">
                  Role
                  <select
                    className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
                    value={newUserForm.role}
                    onChange={(e) => setNewUserForm({ ...newUserForm, role: e.target.value })}
                  >
                    {rolesList.map((r) => (
                      <option key={r.value} value={r.value}>
                        {r.label}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="block font-medium text-slate-700">
                  Firm Name
                  <input
                    className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
                    value={newUserForm.firm_name}
                    onChange={(e) => setNewUserForm({ ...newUserForm, firm_name: e.target.value })}
                  />
                </label>
              </div>
              <label className="block font-medium text-slate-700">
                ICAI Membership Number (optional)
                <input
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
                  value={newUserForm.membership_number}
                  onChange={(e) => setNewUserForm({ ...newUserForm, membership_number: e.target.value })}
                />
              </label>
              <div className="pt-2 flex justify-end gap-2">
                <button
                  type="button"
                  onClick={() => setShowAddModal(false)}
                  className="px-4 py-2 rounded-xl border border-slate-200 text-slate-700 font-semibold cursor-pointer"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={isCreatingUser}
                  className="px-4 py-2 rounded-xl bg-blue-700 hover:bg-blue-800 text-white font-semibold disabled:opacity-60 cursor-pointer"
                >
                  {isCreatingUser ? 'Creating...' : 'Create User'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
};
