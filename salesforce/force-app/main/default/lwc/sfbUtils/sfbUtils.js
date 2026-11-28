// Shared formatting helpers for the SF Backup screens.
const STATUS_THEME = {
    Completed: 'slds-theme_success',
    Running: 'slds-theme_info',
    Partial: 'slds-theme_warning',
    Failed: 'slds-theme_error',
    Cancelled: 'slds-theme_shade',
    ok: 'slds-theme_success',
    failed: 'slds-theme_error',
    queued: 'slds-theme_shade'
};

export function statusClass(status) {
    return `slds-badge ${STATUS_THEME[status] || 'slds-theme_shade'}`;
}

export function errorMessage(error) {
    if (!error) return 'Unknown error';
    if (error.body && error.body.message) return error.body.message;
    return error.message || JSON.stringify(error);
}

export function fmtNumber(n) {
    return n === null || n === undefined ? '—' : Number(n).toLocaleString();
}

export function fmtDateTime(value) {
    if (!value) return '—';
    const d = new Date(value);
    return d.toLocaleString(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
}

export function relative(value) {
    if (!value) return '';
    const diff = (new Date(value).getTime() - Date.now()) / 1000;
    const abs = Math.abs(diff);
    const units = [
        ['day', 86400],
        ['hour', 3600],
        ['minute', 60]
    ];
    for (const [unit, secs] of units) {
        if (abs >= secs) {
            const n = Math.round(abs / secs);
            const label = `${n} ${unit}${n === 1 ? '' : 's'}`;
            return diff < 0 ? `${label} ago` : `in ${label}`;
        }
    }
    return diff < 0 ? 'just now' : 'in under a minute';
}

export function duration(start, end) {
    if (!start) return '—';
    const secs = Math.max(0, ((end ? new Date(end) : new Date()) - new Date(start)) / 1000);
    const h = Math.floor(secs / 3600);
    const m = Math.floor((secs % 3600) / 60);
    return h ? `${h} h ${m} min` : `${m} min`;
}
