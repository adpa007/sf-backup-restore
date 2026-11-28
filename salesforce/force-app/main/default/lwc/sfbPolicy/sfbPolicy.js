import { LightningElement } from 'lwc';
import { ShowToastEvent } from 'lightning/platformShowToastEvent';
import TIME_ZONE from '@salesforce/i18n/timeZone';
import getPolicy from '@salesforce/apex/SFBackupPolicyController.getPolicy';
import savePolicy from '@salesforce/apex/SFBackupPolicyController.savePolicy';
import getObjects from '@salesforce/apex/SFBackupPolicyController.getObjects';
import saveObjects from '@salesforce/apex/SFBackupPolicyController.saveObjects';
import { errorMessage, fmtNumber, fmtDateTime } from 'c/sfbUtils';

const DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
const ZONES = ['Asia/Kolkata', 'Europe/London', 'Europe/Berlin', 'America/New_York', 'America/Chicago',
    'America/Los_Angeles', 'Asia/Singapore', 'Asia/Dubai', 'Australia/Sydney', 'UTC'];
const pad = (n) => String(n).padStart(2, '0');

export default class SfbPolicy extends LightningElement {
    policy;
    loading = true;
    objects;
    objectsError;
    included = new Set();
    mode = 'All';
    search = '';
    objectFilter = 'all';

    scheduleOptions = [
        { label: 'Daily', value: 'Daily' },
        { label: 'Every few hours', value: 'Hourly' },
        { label: 'Only manually', value: 'Manual' }
    ];
    dayOptions = DAYS.map((d) => ({ label: d.slice(0, 3), value: d }));
    fullDayOptions = DAYS.map((d) => ({ label: d, value: d }));
    intervalOptions = [1, 2, 3, 4, 6, 8, 12].map((n) => ({ label: n === 1 ? 'hour' : `${n} hours`, value: String(n) }));
    modeOptions = [
        { label: 'All objects (recommended)', value: 'All' },
        { label: 'Only the objects I tick', value: 'Selected' }
    ];
    objectFilterOptions = [
        { label: 'All', value: 'all' },
        { label: 'Ticked', value: 'in' },
        { label: 'Not ticked', value: 'out' },
        { label: 'Standard objects', value: 'standard' },
        { label: 'Custom objects', value: 'custom' },
        { label: 'Managed package objects', value: 'managed' }
    ];
    objectColumns = [
        { label: 'Object', fieldName: 'label' },
        { label: 'API name', fieldName: 'name' },
        { label: 'Type', fieldName: 'kind', initialWidth: 160 },
        { label: 'Records (last backup)', fieldName: 'lastRecords', type: 'number', initialWidth: 170 }
    ];

    connectedCallback() {
        this.load();
    }

    async load() {
        try {
            this.policy = { ...(await getPolicy()) };
        } catch (e) {
            this.toast('Could not load the policy', errorMessage(e), 'error');
        } finally {
            this.loading = false;
        }
    }

    // ---------------------------------------------------------------- schedule
    get zoneOptions() {
        const zones = new Set([...ZONES, TIME_ZONE, this.policy && this.policy.Time_Zone__c].filter(Boolean));
        return [...zones].map((z) => ({ label: z.replace('_', ' '), value: z }));
    }
    get isDaily() {
        return this.policy.Schedule_Type__c === 'Daily';
    }
    get isHourly() {
        return this.policy.Schedule_Type__c === 'Hourly';
    }
    get timeValue() {
        return `${pad(this.policy.Schedule_Hour__c || 0)}:${pad(this.policy.Schedule_Minute__c || 0)}:00.000`;
    }
    get daysValue() {
        return this.policy.Schedule_Days__c ? this.policy.Schedule_Days__c.split(';') : [];
    }
    get intervalValue() {
        return String(this.policy.Hourly_Interval__c || 4);
    }
    get scheduleSummary() {
        const p = this.policy;
        if (!p.Active__c) return 'Backups are paused. Nothing runs until you switch them back on.';
        const zone = (p.Time_Zone__c || 'UTC').replace('_', ' ');
        if (p.Schedule_Type__c === 'Manual') return 'Backups run only when someone clicks Run backup now.';
        if (p.Schedule_Type__c === 'Hourly') {
            return `A backup runs every ${p.Hourly_Interval__c || 4} hours (${zone} time), with a full backup on the first run each ${p.Full_Backup_Day__c}.`;
        }
        const days = this.daysValue.length ? this.daysValue.map((d) => d.slice(0, 3)).join(', ') : 'every day';
        return `A backup runs at ${pad(p.Schedule_Hour__c || 0)}:${pad(p.Schedule_Minute__c || 0)} ${zone} time on ${days}. It's a full backup on ${p.Full_Backup_Day__c}s, incremental otherwise.`;
    }
    get lastSaved() {
        return this.policy.Id ? `Last saved ${fmtDateTime(this.policy.LastModifiedDate)}` : 'Not saved yet: the defaults shown are in use.';
    }

    setValue(event) {
        this.policy = { ...this.policy, [event.target.dataset.field]: event.detail.value };
    }
    setCheckbox(event) {
        this.policy = { ...this.policy, [event.target.dataset.field]: event.target.checked };
    }
    setNumber(event) {
        const v = event.detail.value === '' ? null : Number(event.detail.value);
        this.policy = { ...this.policy, [event.target.dataset.field]: v };
    }
    setTime(event) {
        const [h, m] = (event.detail.value || '02:00').split(':');
        this.policy = { ...this.policy, Schedule_Hour__c: Number(h), Schedule_Minute__c: Number(m) };
    }
    setDays(event) {
        this.policy = { ...this.policy, Schedule_Days__c: event.detail.value.join(';') || null };
    }
    setInterval(event) {
        this.policy = { ...this.policy, Hourly_Interval__c: Number(event.detail.value) };
    }

    async savePolicy() {
        this.loading = true;
        try {
            const fields = { ...this.policy };
            delete fields.LastModifiedDate;
            delete fields.LastModifiedBy;
            this.policy = { ...(await savePolicy({ policy: fields })) };
            this.toast('Policy saved', this.scheduleSummary, 'success');
        } catch (e) {
            this.toast('Could not save the policy', errorMessage(e), 'error');
        } finally {
            this.loading = false;
        }
    }

    // ----------------------------------------------------------------- objects
    async loadObjects() {
        this.loading = true;
        this.objectsError = null;
        try {
            const rows = await getObjects();
            this.mode = this.policy.Object_Mode__c || 'All';
            this.objects = rows
                .map((o) => ({
                    ...o,
                    label: o.label && !o.label.startsWith('__MISSING') ? o.label : o.name,
                    kind: o.namespace ? `Managed (${o.namespace})` : o.custom ? 'Custom' : 'Standard'
                }))
                .sort((a, b) => a.label.localeCompare(b.label));
            this.included = new Set(rows.filter((o) => o.included).map((o) => o.name));
        } catch (e) {
            this.objectsError = errorMessage(e);
        } finally {
            this.loading = false;
        }
    }

    get shownRows() {
        const term = this.search.toLowerCase();
        const f = this.objectFilter;
        return (this.objects || []).filter((o) => {
            if (term && !o.name.toLowerCase().includes(term) && !o.label.toLowerCase().includes(term)) return false;
            if (f === 'in') return this.included.has(o.name);
            if (f === 'out') return !this.included.has(o.name);
            if (f === 'standard') return !o.custom;
            if (f === 'custom') return o.custom && !o.namespace;
            if (f === 'managed') return !!o.namespace;
            return true;
        });
    }
    get shownSelected() {
        return this.shownRows.filter((o) => this.included.has(o.name)).map((o) => o.name);
    }
    get selectedCount() {
        return fmtNumber(this.included.size);
    }
    get totalCount() {
        return fmtNumber((this.objects || []).length);
    }
    get shownCount() {
        return fmtNumber(this.shownRows.length);
    }

    setMode(event) {
        this.mode = event.detail.value;
    }
    setSearch(event) {
        this.search = event.detail.value || '';
    }
    setObjectFilter(event) {
        this.objectFilter = event.detail.value;
    }
    rowSelection(event) {
        const picked = new Set(event.detail.selectedRows.map((r) => r.name));
        const next = new Set(this.included);
        for (const row of this.shownRows) {
            if (picked.has(row.name)) next.add(row.name);
            else next.delete(row.name);
        }
        this.included = next;
    }
    tickShown() {
        const next = new Set(this.included);
        this.shownRows.forEach((r) => next.add(r.name));
        this.included = next;
    }
    untickShown() {
        const next = new Set(this.included);
        this.shownRows.forEach((r) => next.delete(r.name));
        this.included = next;
    }

    async saveObjects() {
        this.loading = true;
        try {
            const all = (this.objects || []).map((o) => o.name);
            const included = all.filter((n) => this.included.has(n));
            const excluded = all.filter((n) => !this.included.has(n));
            await saveObjects({ mode: this.mode, included, excluded });
            this.policy = { ...this.policy, Object_Mode__c: this.mode };
            this.toast('Object selection saved',
                `${fmtNumber(included.length)} objects will be backed up from the next run.`, 'success');
        } catch (e) {
            this.toast('Could not save the selection', errorMessage(e), 'error');
        } finally {
            this.loading = false;
        }
    }

    toast(title, message, variant) {
        this.dispatchEvent(new ShowToastEvent({ title, message, variant }));
    }
}
