import { LightningElement, api } from 'lwc';
import { ShowToastEvent } from 'lightning/platformShowToastEvent';
import LightningConfirm from 'lightning/confirm';
import getRuns from '@salesforce/apex/SFBackupRunsController.getRuns';
import getRunDetail from '@salesforce/apex/SFBackupRunsController.getRunDetail';
import cancelRun from '@salesforce/apex/SFBackupRunsController.cancelRun';
import startBackup from '@salesforce/apex/SFBackupConsoleController.startBackup';
import { statusClass, errorMessage, fmtNumber, fmtDateTime, duration } from 'c/sfbUtils';

const POLL_MS = 5000;
const OBJECT_STATUS = { ok: 'Done', failed: 'Failed', queued: 'Waiting' };

export default class SfbRuns extends LightningElement {
    runs = [];
    run;
    live;
    notice;
    objectFilter = 'all';
    search = '';
    _selected;
    _timer;

    runColumns = [
        { label: 'Run', fieldName: 'Name', type: 'button', typeAttributes: { label: { fieldName: 'Name' }, variant: 'base', name: 'open' } },
        { label: 'Status', fieldName: 'Status__c' },
        { label: 'Type', fieldName: 'Type__c' },
        { label: 'Started', fieldName: 'started' },
        { label: 'Records', fieldName: 'Records__c', type: 'number' }
    ];
    objectColumns = [
        { label: 'Object', fieldName: 'object' },
        { label: 'Status', fieldName: 'statusLabel', initialWidth: 100 },
        { label: 'Records', fieldName: 'records', type: 'number', initialWidth: 110 },
        { label: 'Error', fieldName: 'error', wrapText: true }
    ];
    filterOptions = [
        { label: 'All objects', value: 'all' },
        { label: 'Failed', value: 'failed' },
        { label: 'Waiting', value: 'queued' },
        { label: 'Done', value: 'ok' }
    ];

    @api
    showRun(runId) {
        this._selected = runId;
        this.loadDetail();
    }

    connectedCallback() {
        this.refresh();
    }
    disconnectedCallback() {
        clearTimeout(this._timer);
    }

    async refresh() {
        try {
            this.runs = await getRuns({ limitSize: 50 });
            if (!this._selected && this.runs.length) this._selected = this.runs[0].Run_Id__c;
            await this.loadDetail();
        } catch (e) {
            this.toast('Could not load backups', errorMessage(e), 'error');
        }
    }

    async loadDetail() {
        clearTimeout(this._timer);
        if (!this._selected) return;
        try {
            const detail = await getRunDetail({ runId: this._selected });
            this.run = detail.run;
            this.live = detail.live;
        } catch (e) {
            this.toast('Could not load the backup', errorMessage(e), 'error');
        }
        if (this.isRunning) {
            // eslint-disable-next-line @lwc/lwc/no-async-operation
            this._timer = setTimeout(() => this.refresh(), POLL_MS);
        }
    }

    get hasRuns() {
        return this.runs.length > 0;
    }
    get runRows() {
        return this.runs.map((r) => ({ ...r, started: fmtDateTime(r.Started__c) }));
    }
    get isRunning() {
        return this.run && this.run.Status__c === 'Running';
    }
    get runBadge() {
        return statusClass(this.run && this.run.Status__c);
    }
    get startedLabel() {
        return fmtDateTime(this.run && this.run.Started__c);
    }
    get durationLabel() {
        return this.run ? duration(this.run.Started__c, this.run.Finished__c) : '';
    }
    get progress() {
        const r = this.run;
        if (!r) return 0;
        if (r.Status__c !== 'Running') return 100;
        return r.Objects_Total__c ? Math.round((100 * (r.Objects_Done__c || 0)) / r.Objects_Total__c) : 0;
    }
    get objectsLabel() {
        return `${fmtNumber(this.run.Objects_Done__c || 0)} / ${fmtNumber(this.run.Objects_Total__c || 0)}`;
    }
    get failedLabel() {
        return fmtNumber(this.run.Objects_Failed__c || 0);
    }
    get recordsLabel() {
        return fmtNumber(this.run.Records__c || 0);
    }
    get filesLabel() {
        return `${fmtNumber(this.run.Files_Copied__c || 0)}${this.run.Files_Failed__c ? ` (${this.run.Files_Failed__c} failed)` : ''}`;
    }
    get allObjects() {
        if (this.live && this.live.objects) return this.live.objects;
        const failed = (this.run && this.run.Failed_Objects__r) || [];
        return failed.map((f) => ({ object: f.Object_Name__c, status: 'failed', error: f.Error__c, records: 0 }));
    }
    get objectRows() {
        const term = this.search.toLowerCase();
        return this.allObjects
            .filter((o) => this.objectFilter === 'all' || o.status === this.objectFilter)
            .filter((o) => !term || o.object.toLowerCase().includes(term))
            .map((o) => ({ ...o, statusLabel: OBJECT_STATUS[o.status] || o.status }));
    }
    get objectCountLabel() {
        const all = this.allObjects;
        const failed = all.filter((o) => o.status === 'failed').length;
        const waiting = all.filter((o) => o.status === 'queued').length;
        return `${fmtNumber(all.length)} objects · ${fmtNumber(failed)} failed · ${fmtNumber(waiting)} waiting · showing ${fmtNumber(this.objectRows.length)}`;
    }

    selectRun(event) {
        this._selected = event.detail.row.Run_Id__c;
        this.loadDetail();
    }
    changeFilter(event) {
        this.objectFilter = event.detail.value;
    }
    changeSearch(event) {
        this.search = event.detail.value || '';
    }

    async runNow(event) {
        const type = event.detail.value;
        try {
            await startBackup({ backupType: type });
            this.notice = `${type === 'FULL' ? 'Full' : 'Incremental'} backup started. It appears here once Azure has listed the objects (a few minutes for orgs with 1,000+ objects).`;
            // eslint-disable-next-line @lwc/lwc/no-async-operation
            setTimeout(() => {
                this._selected = null;
                this.refresh();
            }, 60000);
        } catch (e) {
            this.toast('Could not start the backup', errorMessage(e), 'error');
        }
    }

    async cancel() {
        const ok = await LightningConfirm.open({
            label: 'Cancel this backup?',
            message: 'Objects already copied are kept. Objects not started yet are skipped, and the run is marked Cancelled.',
            theme: 'warning'
        });
        if (!ok) return;
        try {
            await cancelRun({ runId: this.run.Run_Id__c });
            this.toast('Cancelling', 'The backup stops after the objects in progress finish.', 'info');
        } catch (e) {
            this.toast('Could not cancel', errorMessage(e), 'error');
        }
    }

    toast(title, message, variant) {
        this.dispatchEvent(new ShowToastEvent({ title, message, variant }));
    }
}
