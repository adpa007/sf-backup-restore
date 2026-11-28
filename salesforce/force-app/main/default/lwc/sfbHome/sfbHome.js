import { LightningElement } from 'lwc';
import getDashboard from '@salesforce/apex/SFBackupRunsController.getDashboard';
import { statusClass, errorMessage, fmtNumber, fmtDateTime, relative } from 'c/sfbUtils';

const REFRESH_MS = 15000;
const BAR_CLASS = { Completed: 'bar-ok', Partial: 'bar-partial', Failed: 'bar-failed', Running: 'bar-running' };

export default class SfbHome extends LightningElement {
    data;
    loading = true;
    _timer;

    connectedCallback() {
        this.load();
    }
    disconnectedCallback() {
        clearTimeout(this._timer);
    }

    async load() {
        try {
            this.data = await getDashboard();
        } catch (e) {
            this.data = { runs: [], connected: false, serviceError: errorMessage(e), problemsLast7Days: 0 };
        } finally {
            this.loading = false;
        }
        clearTimeout(this._timer);
        // eslint-disable-next-line @lwc/lwc/no-async-operation
        this._timer = setTimeout(() => this.load(), REFRESH_MS);
    }

    get runs() {
        return (this.data && this.data.runs) || [];
    }
    get notConnected() {
        return this.data && this.data.connected === false;
    }
    get running() {
        return this.runs.find((r) => r.Status__c === 'Running');
    }
    get runningPct() {
        const r = this.running;
        return r && r.Objects_Total__c ? Math.round((100 * (r.Objects_Done__c || 0)) / r.Objects_Total__c) : 0;
    }
    get runningLabel() {
        const r = this.running;
        return r ? `${fmtNumber(r.Objects_Done__c || 0)} of ${fmtNumber(r.Objects_Total__c)} objects · ${r.Message__c || ''}` : '';
    }
    get last() {
        return this.runs.find((r) => r.Status__c !== 'Running');
    }
    get lastBadge() {
        return statusClass(this.last && this.last.Status__c);
    }
    get lastWhen() {
        const r = this.last;
        return r ? `${relative(r.Finished__c || r.Started__c)} · ${r.Type__c || ''}` : '';
    }
    get nextRun() {
        return this.data && this.data.service && this.data.service.nextRun;
    }
    get nextRelative() {
        return this.nextRun ? relative(this.nextRun) : 'Not scheduled';
    }
    get nextWhen() {
        return this.nextRun ? fmtDateTime(this.nextRun) : 'Set a schedule under Policies';
    }
    get objectsProtected() {
        const r = this.last;
        return r ? fmtNumber((r.Objects_Total__c || 0) - (r.Objects_Failed__c || 0)) : '—';
    }
    get records30() {
        return fmtNumber(this.data ? this.data.recordsLast30Days : 0);
    }
    get files30() {
        return fmtNumber(this.data ? this.data.filesLast30Days : 0);
    }
    get recent() {
        return this.runs.slice(0, 6).map((r) => ({
            ...r,
            badge: statusClass(r.Status__c),
            when: fmtDateTime(r.Started__c),
            records: fmtNumber(r.Records__c || 0)
        }));
    }
    get bars() {
        const runs = [...this.runs].reverse();
        if (!runs.length) return [];
        const max = Math.max(1, ...runs.map((r) => r.Records__c || 0));
        const slot = 600 / runs.length;
        const w = Math.max(4, slot * 0.7);
        return runs.map((r, i) => {
            const h = Math.max(3, Math.round((150 * (r.Records__c || 0)) / max));
            return {
                key: r.Id,
                x: Math.round(i * slot + (slot - w) / 2),
                y: 160 - h,
                w: Math.round(w),
                h,
                cls: BAR_CLASS[r.Status__c] || 'bar-other',
                title: `${r.Name}: ${r.Status__c}, ${fmtNumber(r.Records__c || 0)} records, ${fmtDateTime(r.Started__c)}`
            };
        });
    }
    get chartStart() {
        const runs = this.runs;
        return runs.length ? fmtDateTime(runs[runs.length - 1].Started__c) : '';
    }
    get chartEnd() {
        return this.runs.length ? fmtDateTime(this.runs[0].Started__c) : '';
    }

    viewRunning() {
        this.navigate('backups', this.running.Run_Id__c);
    }
    openRun(event) {
        this.navigate('backups', event.currentTarget.dataset.id);
    }
    goSetup() {
        this.navigate('setup');
    }
    navigate(tab, runId) {
        this.dispatchEvent(new CustomEvent('navigate', { detail: { tab, runId } }));
    }
}
