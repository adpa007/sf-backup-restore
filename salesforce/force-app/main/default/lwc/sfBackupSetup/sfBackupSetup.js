import { LightningElement } from 'lwc';
import { ShowToastEvent } from 'lightning/platformShowToastEvent';
import getStatus from '@salesforce/apex/SFBackupSetupController.getStatus';
import saveConnection from '@salesforce/apex/SFBackupSetupController.saveConnection';
import testConnection from '@salesforce/apex/SFBackupSetupController.testConnection';
import startBackup from '@salesforce/apex/SFBackupConsoleController.startBackup';

function errorMessage(error) {
    if (error && error.body && error.body.message) return error.body.message;
    return (error && error.message) || 'Unknown error';
}

export default class SfBackupSetup extends LightningElement {
    status;
    loading = true;
    functionUrl = '';
    functionKey = '';
    testOk = false;
    testMessage;

    connectedCallback() {
        this.refresh();
    }

    async refresh() {
        this.loading = true;
        try {
            this.status = await getStatus();
            if (this.status.functionUrl) this.functionUrl = this.status.functionUrl;
            this.dispatchEvent(new CustomEvent('statuschange', { detail: { connected: this.status.connected } }));
        } catch (e) {
            this.toast('Could not read the setup', errorMessage(e), 'error');
        } finally {
            this.loading = false;
        }
    }

    get step1Class() {
        return this.status && this.status.connected ? 'step step-done' : 'step';
    }
    get step3Class() {
        return this.status && this.status.connected ? 'step step-done' : 'step';
    }
    get step4Class() {
        return this.testOk ? 'step step-done' : 'step';
    }
    get notConnected() {
        return !(this.status && this.status.connected);
    }
    get cannotSave() {
        return !this.functionUrl || !this.functionKey;
    }
    get cannotBackup() {
        return !this.testOk;
    }
    get testClass() {
        return this.testOk ? 'slds-m-top_small slds-text-color_success' : 'slds-m-top_small slds-text-color_error';
    }

    handleUrl(event) {
        this.functionUrl = event.detail.value;
    }
    handleKey(event) {
        this.functionKey = event.detail.value;
    }

    openAppManager() {
        window.open(this.status.appManagerUrl, '_blank');
    }
    openDeploy() {
        window.open(this.status.deployToAzureUrl, '_blank');
    }

    async copy(event) {
        const value = event.currentTarget.dataset.value;
        try {
            await navigator.clipboard.writeText(value);
            this.toast('Copied', value, 'success');
        } catch (e) {
            this.toast('Copy this value', value, 'info');
        }
    }

    async save() {
        this.loading = true;
        try {
            this.status = await saveConnection({ functionUrl: this.functionUrl, functionKey: this.functionKey });
            this.functionKey = '';
            this.toast('Connection saved', 'Now test it.', 'success');
            this.dispatchEvent(new CustomEvent('statuschange', { detail: { connected: this.status.connected } }));
        } catch (e) {
            this.toast('Could not save the connection', errorMessage(e), 'error');
        } finally {
            this.loading = false;
        }
    }

    async test() {
        this.loading = true;
        try {
            const result = await testConnection();
            this.testOk = result.ok;
            this.testMessage = result.message;
        } catch (e) {
            this.testOk = false;
            this.testMessage = errorMessage(e);
        } finally {
            this.loading = false;
        }
    }

    async firstBackup() {
        try {
            await startBackup({ backupType: 'FULL' });
            this.toast('First backup started', 'It appears on the Backups tab when it finishes.', 'success');
        } catch (e) {
            this.toast('Could not start the backup', errorMessage(e), 'error');
        }
    }

    toast(title, message, variant) {
        this.dispatchEvent(new ShowToastEvent({ title, message, variant }));
    }
}
