import { LightningElement } from 'lwc';
import { ShowToastEvent } from 'lightning/platformShowToastEvent';
import LightningConfirm from 'lightning/confirm';
import listSnapshots from '@salesforce/apex/SFBackupConsoleController.listSnapshots';
import getSnapshot from '@salesforce/apex/SFBackupConsoleController.getSnapshot';
import startBackup from '@salesforce/apex/SFBackupConsoleController.startBackup';
import createRestoreJob from '@salesforce/apex/SFBackupConsoleController.createRestoreJob';
import startPreview from '@salesforce/apex/SFBackupConsoleController.startPreview';
import getPreview from '@salesforce/apex/SFBackupConsoleController.getPreview';
import startRestore from '@salesforce/apex/SFBackupConsoleController.startRestore';
import cancelRestore from '@salesforce/apex/SFBackupConsoleController.cancelRestore';
import getJob from '@salesforce/apex/SFBackupConsoleController.getJob';
import recentJobs from '@salesforce/apex/SFBackupConsoleController.recentJobs';
import getFields from '@salesforce/apex/SFBackupConsoleController.getFields';
import getChildRelationships from '@salesforce/apex/SFBackupConsoleController.getChildRelationships';

const PREVIEW_POLL_MS = 3000;
const JOB_POLL_MS = 4000;
const FINAL_STATES = ['Completed', 'Completed_With_Errors', 'Failed', 'Cancelled'];

const MODE_HELP = {
    restore_deleted: 'Brings back records that were deleted. Records in the recycle bin are undeleted with their original Id; purged ones are re-created and their related records re-linked.',
    revert: 'Writes the backed-up values back onto existing records, and restores any that were deleted.',
    insert_new: 'Creates new copies of the backed-up records, leaving existing ones untouched.'
};

const STATUS_LABELS = {
    missing: 'Gone (will be re-created)',
    deleted: 'In recycle bin (will be undeleted)',
    changed: 'Changed since backup',
    unchanged: 'Unchanged'
};

let conditionKey = 0;

function emptyForm() {
    return {
        snapshot: null,
        object: null,
        mode: 'restore_deleted',
        ids: '',
        conditions: [],
        match: 'all',
        children: [],
        includeFiles: true
    };
}

function errorMessage(error) {
    if (!error) return 'Unknown error';
    if (error.body && error.body.message) return error.body.message;
    if (Array.isArray(error.body)) return error.body.map((e) => e.message).join(', ');
    return error.message || JSON.stringify(error);
}

function runIdToDate(runId) {
    // 20261128T202800Z -> Date
    const m = /^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})Z$/.exec(runId || '');
    return m ? new Date(Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +m[6])) : null;
}

export default class SfBackupConsole extends LightningElement {
    activeTab = 'home';
    setupChecked = false;

    // backups
    snapshots = [];
    loadingSnapshots = false;
    snapshotsLoaded = false;
    backupNotice;

    // restore form
    step = 'select';
    form = emptyForm();
    manifestObjects = [];
    fields = [];
    childRelationships = [];

    // preview
    jobId;
    previewBusy = false;
    previewError;
    previewSummary;
    previewRows = [];
    previewTotal = 0;
    page = 1;
    rowStatus = '';

    // restore
    job;
    history = [];

    _timer;

    snapshotColumns = [
        { label: 'Backup time', fieldName: 'when', type: 'text' },
        { label: 'Type', fieldName: 'type' },
        { label: 'Status', fieldName: 'status' },
        { label: 'Records', fieldName: 'records', type: 'number' },
        { label: 'Objects ok / failed', fieldName: 'objects' },
        { label: 'Files copied', fieldName: 'filesCopied', type: 'number' },
        {
            type: 'action',
            typeAttributes: { rowActions: [{ label: 'Restore from this backup', name: 'restore' }] }
        }
    ];

    previewColumns = [
        { label: 'Object', fieldName: 'object' },
        { label: 'Record', fieldName: 'name' },
        { label: 'Id in backup', fieldName: 'id' },
        { label: 'Status', fieldName: 'statusLabel' },
        { label: 'Changed fields', fieldName: 'changedText', wrapText: true }
    ];

    historyColumns = [
        { label: 'Job', fieldName: 'url', type: 'url', typeAttributes: { label: { fieldName: 'Name' }, target: '_blank' } },
        { label: 'Status', fieldName: 'Status__c' },
        { label: 'Object', fieldName: 'Object_Name__c' },
        { label: 'Mode', fieldName: 'Mode__c' },
        { label: 'Processed', fieldName: 'Records_Processed__c', type: 'number' },
        { label: 'Failed', fieldName: 'Records_Failed__c', type: 'number' },
        { label: 'Requested by', fieldName: 'requestedBy' },
        { label: 'Created', fieldName: 'CreatedDate', type: 'date', typeAttributes: { year: 'numeric', month: 'short', day: '2-digit', hour: '2-digit', minute: '2-digit' } }
    ];

    modeOptions = [
        { label: 'Restore deleted records', value: 'restore_deleted' },
        { label: 'Revert changed values', value: 'revert' },
        { label: 'Insert as new copies', value: 'insert_new' }
    ];

    operatorOptions = [
        { label: 'equals', value: 'eq' },
        { label: 'not equal to', value: 'ne' },
        { label: 'contains', value: 'contains' },
        { label: 'starts with', value: 'starts' },
        { label: 'greater than', value: 'gt' },
        { label: 'greater or equal', value: 'gte' },
        { label: 'less than', value: 'lt' },
        { label: 'less or equal', value: 'lte' },
        { label: 'is one of (comma-separated)', value: 'in' },
        { label: 'is blank', value: 'blank' },
        { label: 'is not blank', value: 'notblank' }
    ];

    matchOptions = [
        { label: 'All', value: 'all' },
        { label: 'Any', value: 'any' }
    ];

    statusFilterOptions = [
        { label: 'All records', value: '' },
        { label: STATUS_LABELS.missing, value: 'missing' },
        { label: STATUS_LABELS.deleted, value: 'deleted' },
        { label: STATUS_LABELS.changed, value: 'changed' },
        { label: STATUS_LABELS.unchanged, value: 'unchanged' }
    ];

    connectedCallback() {
        this.loadSnapshots();
    }

    disconnectedCallback() {
        this.stopTimer();
    }

    // ------------------------------------------------------------ getters
    get hasSnapshots() {
        return this.snapshots.length > 0;
    }
    get snapshotsEmpty() {
        return this.snapshotsLoaded && this.snapshots.length === 0;
    }
    get snapshotOptions() {
        return this.snapshots
            .filter((s) => s.status === 'Completed' || s.status === 'Partial')
            .map((s) => ({ label: `${s.when} (${s.type.toLowerCase()})`, value: s.id }));
    }
    objectSearch = '';

    get objectOptions() {
        const term = this.objectSearch.toLowerCase();
        const keep = (o) => !term || o.toLowerCase().includes(term) || o === this.form.object;
        return this.manifestObjects.filter(keep).slice(0, 200).map((o) => ({ label: o, value: o }));
    }
    get objectPlaceholder() {
        const n = this.objectOptions.length;
        return this.objectSearch ? `${n} match${n === 1 ? '' : 'es'}${n === 200 ? ' (first 200)' : ''}` : 'Choose an object';
    }
    handleObjectSearch(event) {
        this.objectSearch = event.detail.value || '';
    }
    get noSnapshotChosen() {
        return !this.form.snapshot;
    }
    get modeHelp() {
        return MODE_HELP[this.form.mode];
    }
    get fieldOptions() {
        return this.fields.map((f) => ({ label: `${f.label} (${f.name})`, value: f.name }));
    }
    get hasManyConditions() {
        return this.form.conditions.length > 1;
    }
    get noFilter() {
        return !this.form.ids.trim() && this.form.conditions.length === 0;
    }
    get childOptions() {
        const inBackup = new Set(this.manifestObjects);
        return this.childRelationships
            .filter((r) => inBackup.has(r.object))
            .map((r) => ({ label: `${r.label} (${r.object}.${r.field})`, value: `${r.object}|${r.field}` }));
    }
    get hasChildOptions() {
        return this.childOptions.length > 0;
    }
    get cannotPreview() {
        const incomplete = this.form.conditions.some((c) => !c.field || !c.op);
        return !this.form.snapshot || !this.form.object || incomplete;
    }
    get isSelectStep() {
        return this.step === 'select';
    }
    get isPreviewStep() {
        return this.step === 'preview';
    }
    get isRestoreStep() {
        return this.step === 'restore';
    }
    get summaryCards() {
        if (!this.previewSummary) return [];
        const cards = this.previewSummary.objects.map((o) => ({
            name: o.name,
            total: o.total,
            detail: `${o.missing} gone · ${o.deleted} in recycle bin · ${o.changed} changed · ${o.unchanged} unchanged`
        }));
        const files = this.previewSummary.files || {};
        if (files.links || files.attachments) {
            cards.push({ name: 'Files', total: (files.links || 0) + (files.attachments || 0), detail: `${files.links || 0} file links · ${files.attachments || 0} attachments` });
        }
        return cards;
    }
    get cannotRestore() {
        return this.previewBusy || !this.previewSummary || this.previewSummary.to_restore === 0;
    }
    get pageLabel() {
        if (!this.previewTotal) return 'No records';
        const start = (this.page - 1) * 50 + 1;
        const end = Math.min(this.page * 50, this.previewTotal);
        return `${start}–${end} of ${this.previewTotal}`;
    }
    get isFirstPage() {
        return this.page <= 1;
    }
    get isLastPage() {
        return this.page * 50 >= this.previewTotal;
    }
    get jobProgress() {
        return this.job && this.job.Progress__c ? this.job.Progress__c : 0;
    }
    get jobProcessed() {
        return (this.job && this.job.Records_Processed__c) || 0;
    }
    get jobFailed() {
        return (this.job && this.job.Records_Failed__c) || 0;
    }
    get jobTotal() {
        return (this.job && this.job.Records_Total__c) || 0;
    }
    get jobRunning() {
        return this.job && !FINAL_STATES.includes(this.job.Status__c);
    }
    get jobStatusLabel() {
        return this.job ? (this.job.Status__c || '').replace(/_/g, ' ').toLowerCase() : '';
    }
    get jobUrl() {
        return this.job ? `/lightning/r/Restore_Job__c/${this.job.Id}/view` : '#';
    }
    get hasResultFile() {
        return this.job && this.job.ContentDocumentLinks && this.job.ContentDocumentLinks.length > 0;
    }

    // ------------------------------------------------------------ setup
    handleNavigate(event) {
        const { tab, runId } = event.detail;
        this.activeTab = tab;
        if (runId) {
            // the Backups tab renders lazily; give it a moment before asking it to open the run
            // eslint-disable-next-line @lwc/lwc/no-async-operation
            setTimeout(() => {
                const runs = this.template.querySelector('c-sfb-runs');
                if (runs) runs.showRun(runId);
            }, 300);
        }
    }

    handleSetupStatus(event) {
        // Open on Setup until the Azure connection is saved.
        if (!event.detail.connected && !this.setupChecked) {
            this.activeTab = 'setup';
        }
        this.setupChecked = true;
    }

    // ------------------------------------------------------------ backups
    handleTabActive(event) {
        this.activeTab = event.target.value;
        if (this.activeTab === 'history') this.loadHistory();
        if (this.activeTab === 'restore' && !this.snapshotsLoaded) this.loadSnapshots();
    }

    async loadSnapshots() {
        this.loadingSnapshots = true;
        try {
            const data = (await listSnapshots()) || [];
            this.snapshots = data.map((s) => {
                const when = runIdToDate(s.id);
                return {
                    ...s,
                    when: when ? when.toLocaleString() : s.id,
                    objects: `${s.objectsOk || 0} / ${s.objectsFailed || 0}`
                };
            });
        } catch (e) {
            this.toast('Could not load backups', errorMessage(e), 'error');
        } finally {
            this.loadingSnapshots = false;
            this.snapshotsLoaded = true;
        }
    }

    async handleRunBackup(event) {
        const type = event.detail.value;
        try {
            await startBackup({ backupType: type });
            this.backupNotice = `${type === 'FULL' ? 'Full' : 'Incremental'} backup started. It appears in the list when it finishes; refresh to check.`;
        } catch (e) {
            this.toast('Could not start the backup', errorMessage(e), 'error');
        }
    }

    handleSnapshotAction(event) {
        if (event.detail.action.name === 'restore') {
            this.resetRestore();
            this.activeTab = 'restore';
            this.applySnapshot(event.detail.row.id);
        }
    }

    // ---------------------------------------------------------- restore form
    handleSnapshotChange(event) {
        this.applySnapshot(event.detail.value);
    }

    async applySnapshot(snapshotId) {
        this.form = { ...this.form, snapshot: snapshotId, object: null, children: [], conditions: [] };
        this.manifestObjects = [];
        try {
            const manifest = await getSnapshot({ snapshotId });
            this.manifestObjects = Object.keys(manifest.objects || {})
                .filter((name) => manifest.objects[name].status === 'ok')
                .sort();
        } catch (e) {
            this.toast('Could not read the backup', errorMessage(e), 'error');
        }
    }

    async handleObjectChange(event) {
        const objectName = event.detail.value;
        this.form = { ...this.form, object: objectName, conditions: [], children: [] };
        try {
            const [fields, rels] = await Promise.all([
                getFields({ objectName }),
                getChildRelationships({ objectName })
            ]);
            this.fields = fields.sort((a, b) => a.label.localeCompare(b.label));
            this.childRelationships = rels;
        } catch (e) {
            this.toast('Could not read the object', errorMessage(e), 'error');
        }
    }

    handleModeChange(event) {
        this.form = { ...this.form, mode: event.detail.value };
    }
    handleIdsChange(event) {
        this.form = { ...this.form, ids: event.detail.value };
    }
    handleAddCondition() {
        conditionKey += 1;
        this.form = { ...this.form, conditions: [...this.form.conditions, { key: `c${conditionKey}`, field: null, op: 'eq', value: '' }] };
    }
    handleRemoveCondition(event) {
        const index = Number(event.currentTarget.dataset.index);
        this.form = { ...this.form, conditions: this.form.conditions.filter((_, i) => i !== index) };
    }
    handleConditionChange(event) {
        const index = Number(event.target.dataset.index);
        const prop = event.target.dataset.prop;
        const conditions = this.form.conditions.map((c, i) => (i === index ? { ...c, [prop]: event.detail.value } : c));
        this.form = { ...this.form, conditions };
    }
    handleMatchChange(event) {
        this.form = { ...this.form, match: event.detail.value };
    }
    handleChildrenChange(event) {
        this.form = { ...this.form, children: event.detail.value };
    }
    handleFilesChange(event) {
        this.form = { ...this.form, includeFiles: event.target.checked };
    }

    buildRequest() {
        const ids = this.form.ids.split(/[\s,;]+/).map((s) => s.trim()).filter(Boolean);
        return {
            snapshot: this.form.snapshot,
            object: this.form.object,
            mode: this.form.mode,
            include_files: this.form.includeFiles,
            filter: {
                ids,
                match: this.form.match,
                conditions: this.form.conditions.map(({ field, op, value }) => ({ field, op, value }))
            },
            children: this.form.children.map((v) => {
                const [object, field] = v.split('|');
                return { object, field, parent: this.form.object };
            })
        };
    }

    // -------------------------------------------------------------- preview
    async handlePreview() {
        if (this.noFilter) {
            const ok = await LightningConfirm.open({
                label: 'Preview every record?',
                message: `You haven't added Ids or conditions, so every ${this.form.object} record in the backup is included. Continue?`,
                theme: 'warning'
            });
            if (!ok) return;
        }
        this.step = 'preview';
        this.previewBusy = true;
        this.previewError = null;
        this.previewSummary = null;
        this.previewRows = [];
        try {
            this.jobId = await createRestoreJob({ requestJson: JSON.stringify(this.buildRequest()) });
            await startPreview({ jobId: this.jobId });
            this.pollPreview();
        } catch (e) {
            this.previewBusy = false;
            this.previewError = errorMessage(e);
        }
    }

    pollPreview() {
        this.stopTimer();
        // eslint-disable-next-line @lwc/lwc/no-async-operation
        this._timer = setTimeout(() => this.checkPreview(), PREVIEW_POLL_MS);
    }

    async checkPreview() {
        try {
            const res = await getPreview({ jobId: this.jobId, page: this.page, status: this.rowStatus, objectName: null });
            if (res.status === 'Failed') {
                this.previewBusy = false;
                this.previewError = res.error || 'The preview failed.';
                return;
            }
            if (res.status === 'Previewing' || !res.summary) {
                this.pollPreview();
                return;
            }
            this.previewBusy = false;
            this.previewSummary = res.summary;
            this.applyPage(res.page);
        } catch (e) {
            this.previewBusy = false;
            this.previewError = errorMessage(e);
        }
    }

    applyPage(page) {
        const rows = (page && page.rows) || [];
        this.previewTotal = (page && page.total) || 0;
        this.previewRows = rows.map((r, i) => ({
            ...r,
            key: `${r.object}-${r.id}-${i}`,
            statusLabel: STATUS_LABELS[r.status] || r.status,
            changedText: (r.changed || []).join(', ')
        }));
    }

    async loadPage() {
        try {
            const res = await getPreview({ jobId: this.jobId, page: this.page, status: this.rowStatus, objectName: null });
            this.applyPage(res.page);
        } catch (e) {
            this.toast('Could not load preview rows', errorMessage(e), 'error');
        }
    }

    handleRowStatusChange(event) {
        this.rowStatus = event.detail.value;
        this.page = 1;
        this.loadPage();
    }
    handlePrevPage() {
        this.page -= 1;
        this.loadPage();
    }
    handleNextPage() {
        this.page += 1;
        this.loadPage();
    }
    handleBack() {
        this.stopTimer();
        this.step = 'select';
    }

    // -------------------------------------------------------------- restore
    async handleStartRestore() {
        const s = this.previewSummary;
        const ok = await LightningConfirm.open({
            label: 'Start the restore?',
            message: `This writes ${s.to_restore} record(s) back into Salesforce (${this.modeOptions.find((m) => m.value === this.form.mode).label.toLowerCase()}). Automation is bypassed for the integration user while it runs.`,
            theme: 'warning'
        });
        if (!ok) return;
        try {
            this.job = await startRestore({ jobId: this.jobId });
            this.step = 'restore';
            this.pollJob();
        } catch (e) {
            this.toast('Could not start the restore', errorMessage(e), 'error');
        }
    }

    pollJob() {
        this.stopTimer();
        // eslint-disable-next-line @lwc/lwc/no-async-operation
        this._timer = setTimeout(() => this.checkJob(), JOB_POLL_MS);
    }

    async checkJob() {
        try {
            this.job = await getJob({ jobId: this.jobId });
            if (this.jobRunning) {
                this.pollJob();
            } else {
                const variant = this.job.Status__c === 'Completed' ? 'success' : this.job.Status__c === 'Failed' ? 'error' : 'warning';
                this.toast(`Restore ${this.jobStatusLabel}`, `${this.job.Name} finished.`, variant);
            }
        } catch (e) {
            this.toast('Could not read the restore status', errorMessage(e), 'error');
            this.pollJob();
        }
    }

    async handleCancel() {
        const ok = await LightningConfirm.open({
            label: 'Cancel the restore?',
            message: 'Records already restored stay restored. The rest are skipped.',
            theme: 'warning'
        });
        if (!ok) return;
        try {
            await cancelRestore({ jobId: this.jobId });
            this.toast('Cancelling', 'The restore stops after the current batch.', 'info');
        } catch (e) {
            this.toast('Could not cancel', errorMessage(e), 'error');
        }
    }

    handleNewRestore() {
        this.resetRestore();
    }

    resetRestore() {
        this.stopTimer();
        this.step = 'select';
        this.form = emptyForm();
        this.jobId = null;
        this.job = null;
        this.previewSummary = null;
        this.previewRows = [];
        this.previewError = null;
        this.page = 1;
        this.rowStatus = '';
    }

    // -------------------------------------------------------------- history
    async loadHistory() {
        try {
            const jobs = await recentJobs();
            this.history = jobs.map((j) => ({
                ...j,
                url: `/lightning/r/Restore_Job__c/${j.Id}/view`,
                requestedBy: j.Requested_By__r ? j.Requested_By__r.Name : '',
                Status__c: (j.Status__c || '').replace(/_/g, ' ')
            }));
        } catch (e) {
            this.toast('Could not load restore history', errorMessage(e), 'error');
        }
    }

    // -------------------------------------------------------------- helpers
    stopTimer() {
        if (this._timer) {
            clearTimeout(this._timer);
            this._timer = null;
        }
    }

    toast(title, message, variant) {
        this.dispatchEvent(new ShowToastEvent({ title, message, variant }));
    }
}

