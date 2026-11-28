// Compiles every LWC bundle so template and JavaScript errors fail CI before a deploy does.
import { transformSync } from '@lwc/compiler';
import fs from 'fs';
import path from 'path';

const root = 'salesforce/force-app/main/default/lwc';
let failed = false;
for (const name of fs.readdirSync(root)) {
  for (const file of fs.readdirSync(path.join(root, name))) {
    if (!/\.(js|html|css)$/.test(file)) continue;
    const full = path.join(root, name, file);
    try {
      transformSync(fs.readFileSync(full, 'utf8'), full, { namespace: 'c', name });
      console.log(`ok   ${full}`);
    } catch (e) {
      failed = true;
      console.error(`FAIL ${full}: ${e.message}`);
    }
  }
}
process.exit(failed ? 1 : 0);
