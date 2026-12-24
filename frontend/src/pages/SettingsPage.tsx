import React, { useEffect, useState } from 'react';
import {
  Shield,
  Lock,
  UserCheck,
  CheckCircle2,
  Key,
  Database,
  Fingerprint,
} from 'lucide-react';
import { Header } from '../components/Header';
import { api } from '../services/api';

export const SettingsPage: React.FC = () => {
  const [user, setUser] = useState<any>(null);
  const [health, setHealth] = useState<any>(null);
  const [currentPassword, setCurrentPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [pwdSaving, setPwdSaving] = useState(false);
  const [pwdMessage, setPwdMessage] = useState<{ type: 'ok' | 'err'; text: string } | null>(null);

  useEffect(() => {
    api.getCurrentUser().then((u) => {
      if (u && !Array.isArray(u)) setUser(u);
    }).catch(() => {});
    api.getHealthStatus().then((h) => {
      if (h) setHealth(h);
    }).catch(() => {});
  }, []);

  const handlePasswordSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setPwdMessage(null);
    if (newPassword !== confirmPassword) {
      setPwdMessage({ type: 'err', text: 'New password and confirmation do not match.' });
      return;
    }
    setPwdSaving(true);
    try {
      const res = await api.changePassword(currentPassword, newPassword);
      setPwdMessage({ type: 'ok', text: res.detail || 'Password updated successfully.' });
      setCurrentPassword('');
      setNewPassword('');
      setConfirmPassword('');
    } catch (err: any) {
      setPwdMessage({ type: 'err', text: err?.message || 'Unable to change password.' });
    } finally {
      setPwdSaving(false);
    }
  };

  return (
    <div className="min-h-screen bg-slate-50/70">
      <Header
        title="Settings & Access Control"
        subtitle="Account security, enforced SA 220 separation-of-duties policies, cryptographic integrity, and system health"
      />

      <main className="p-8 max-w-7xl mx-auto space-y-8">
        {/* Statutory Assurance & Integrity Guardrails */}
        <div className="bg-gradient-to-r from-blue-900 to-[#0a1128] rounded-3xl p-6 text-white shadow-md flex items-center justify-between">
          <div className="space-y-1">
            <div className="flex items-center gap-2">
              <Shield className="w-5 h-5 text-[#00e5ff]" />
              <h2 className="text-base font-bold">ICAI Professional Sign-Off &amp; Ethics Policy</h2>
            </div>
            <p className="text-xs text-blue-200 max-w-2xl leading-relaxed">
              Captrix strictly enforces the professional code of ethics. The system never fabricates an ICAI Unique Document Identification Number (UDIN), CA digital signature, or statutory sign-off. All exported reports are branded as draft workpapers until explicitly approved by an authorized Chartered Accountant.
            </p>
          </div>
          <div className="hidden sm:flex items-center gap-2 bg-blue-950/80 px-4 py-2 rounded-xl border border-blue-800 text-xs font-semibold text-blue-300">
            <Fingerprint className="w-4 h-4 text-[#00e5ff]" />
            <span>SA 220 Enforced</span>
          </div>
        </div>

        {/* Account Security & System Policies Grid */}
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          {/* Account & Password Management */}
          <div className="bg-white rounded-2xl border border-slate-200/90 p-6 shadow-xs space-y-5">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-3">
                <div className="w-9 h-9 rounded-xl bg-blue-50 text-blue-600 flex items-center justify-center font-bold">
                  <Key className="w-5 h-5" />
                </div>
                <div>
                  <h3 className="text-sm font-bold text-slate-900">Account Profile &amp; Password</h3>
                  <p className="text-xs text-slate-500">Manage your signed-in Captrix credentials</p>
                </div>
              </div>
              {user && (
                <span className="text-[11px] font-bold px-2.5 py-1 rounded-full bg-blue-50 text-blue-700 border border-blue-200">
                  {user.role || (user.is_superuser ? 'ADMIN' : 'AUDITOR')}
                </span>
              )}
            </div>

            {user && (
              <div className="grid grid-cols-2 gap-3 bg-slate-50 p-3.5 rounded-xl border border-slate-200/70 text-xs">
                <div>
                  <span className="text-[10px] uppercase font-bold text-slate-400">Username</span>
                  <div className="font-semibold text-slate-900 mt-0.5">{user.username}</div>
                </div>
                <div>
                  <span className="text-[10px] uppercase font-bold text-slate-400">Firm / Membership No.</span>
                  <div className="font-semibold text-slate-900 mt-0.5">
                    {user.firm_name || 'Unassigned'} {user.membership_number ? `(${user.membership_number})` : ''}
                  </div>
                </div>
              </div>
            )}

            <form onSubmit={handlePasswordSubmit} className="space-y-3 text-xs">
              <div>
                <label htmlFor="current-password" className="font-semibold text-slate-700 block mb-1">Current Password</label>
                <input
                  id="current-password"
                  type="password"
                  required
                  value={currentPassword}
                  onChange={(e) => setCurrentPassword(e.target.value)}
                  className="w-full rounded-xl border border-slate-300 px-3 py-2 text-xs"
                />
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div>
                  <label htmlFor="new-password" className="font-semibold text-slate-700 block mb-1">New Password (min 8 chars)</label>
                  <input
                    id="new-password"
                    type="password"
                    required
                    minLength={8}
                    value={newPassword}
                    onChange={(e) => setNewPassword(e.target.value)}
                    className="w-full rounded-xl border border-slate-300 px-3 py-2 text-xs"
                  />
                </div>
                <div>
                  <label htmlFor="confirm-password" className="font-semibold text-slate-700 block mb-1">Confirm New Password</label>
                  <input
                    id="confirm-password"
                    type="password"
                    required
                    minLength={8}
                    value={confirmPassword}
                    onChange={(e) => setConfirmPassword(e.target.value)}
                    className="w-full rounded-xl border border-slate-300 px-3 py-2 text-xs"
                  />
                </div>
              </div>
              {pwdMessage && (
                <p role="alert" className={`text-xs font-medium ${pwdMessage.type === 'ok' ? 'text-emerald-700' : 'text-rose-700'}`}>
                  {pwdMessage.text}
                </p>
              )}
              <button
                type="submit"
                disabled={pwdSaving}
                className="px-4 py-2 rounded-xl bg-blue-600 hover:bg-blue-700 text-white font-semibold text-xs transition cursor-pointer disabled:opacity-50"
              >
                {pwdSaving ? 'Updating Password...' : 'Update Password'}
              </button>
            </form>
          </div>

          {/* Enforced Quality & Security Policies + System Health */}
          <div className="bg-white rounded-2xl border border-slate-200/90 p-6 shadow-xs space-y-5">
            <div className="flex items-center gap-3">
              <div className="w-9 h-9 rounded-xl bg-blue-50 text-blue-600 flex items-center justify-center font-bold">
                <UserCheck className="w-5 h-5" />
              </div>
              <div>
                <h3 className="text-sm font-bold text-slate-900">Separation of Duties (SA 220 / SQC 1)</h3>
                <p className="text-xs text-slate-500">System-enforced statutory audit guardrails (non-disableable)</p>
              </div>
            </div>

            <div className="space-y-3">
              {[
                {
                  title: 'Preparer-Reviewer Segregation',
                  desc: 'Preparers cannot approve their own SA 230 working papers or partner authorization.',
                },
                {
                  title: 'Draft Watermarking & Opinion Lock',
                  desc: 'PDF/Excel exports remain marked DRAFT until statutory gates & UDIN sign-off pass.',
                },
                {
                  title: 'SHA-256 Cryptographic Immutability',
                  desc: 'Uploaded client files and exported ZIP audit archives are SHA-256 checksummed.',
                },
              ].map((policy) => (
                <div key={policy.title} className="flex items-center justify-between p-3.5 bg-slate-50 rounded-xl border border-slate-100">
                  <div>
                    <div className="text-xs font-bold text-slate-800">{policy.title}</div>
                    <div className="text-[11px] text-slate-500">{policy.desc}</div>
                  </div>
                  <span className="inline-flex items-center gap-1 text-[10px] font-bold px-2.5 py-1 rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200 shrink-0">
                    <CheckCircle2 className="w-3 h-3" />
                    ENFORCED
                  </span>
                </div>
              ))}
            </div>

            <div className="pt-2 border-t border-slate-100 flex items-center justify-between text-xs">
              <span className="flex items-center gap-1.5 font-semibold text-slate-700">
                <Database className="w-4 h-4 text-blue-600" />
                System Runtime Diagnostics
              </span>
              <span className="text-[11px] font-mono text-emerald-700 bg-emerald-50 px-2.5 py-0.5 rounded border border-emerald-200">
                {health ? `DB: ${health.dependencies?.database || 'ok'} • Storage: ${health.dependencies?.media_storage || 'ok'}` : 'Active'}
              </span>
            </div>
          </div>

          {/* User Role Matrix */}
          <div className="bg-white rounded-2xl border border-slate-200/90 p-6 shadow-xs space-y-5 lg:col-span-2">
            <div className="flex items-center gap-3">
              <div className="w-9 h-9 rounded-xl bg-purple-50 text-purple-600 flex items-center justify-center font-bold">
                <Lock className="w-5 h-5" />
              </div>
              <div>
                <h3 className="text-sm font-bold text-slate-900">User Role Permissions</h3>
                <p className="text-xs text-slate-500">Engagement-level permissions matrix enforced by backend RBAC</p>
              </div>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-3 text-xs">
              {[
                { role: 'Partner (CA)', desc: 'Full authority, final engagement sign-off, SA 705 qualifications, and report release.', color: 'border-purple-200 bg-purple-50/60 text-purple-900' },
                { role: 'Audit Manager', desc: 'Workpaper review, review queue clearance, materiality benchmarking, procedure assignment.', color: 'border-blue-200 bg-blue-50/60 text-blue-900' },
                { role: 'Senior Auditor', desc: 'Substantive testing, GL scrutiny, reconciliation approval, audit exception tagging.', color: 'border-teal-200 bg-teal-50/60 text-teal-900' },
                { role: 'Preparer / Articled Assistant', desc: 'Document upload, routine data normalization, drafting initial workpapers.', color: 'border-slate-200 bg-slate-50 text-slate-800' },
              ].map((r) => (
                <div key={r.role} className={`p-3 rounded-xl border ${r.color}`}>
                  <div className="font-bold">{r.role}</div>
                  <div className="text-[11px] opacity-90 mt-0.5">{r.desc}</div>
                </div>
              ))}
            </div>
          </div>
        </div>
      </main>
    </div>
  );
};

export default SettingsPage;
