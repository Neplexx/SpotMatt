// Build avec le bon préfixe puis publie web/build sur la branche gh-pages (GitHub Pages).
import { execSync } from 'node:child_process';
import ghpages from 'gh-pages';
import { readFileSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createInterface } from 'node:readline/promises';

const b64 = (u) => Buffer.from(u).toString('base64');

// Chiffre le bundle (PBKDF2 + AES-GCM) : le fichier publié est illisible sans le mot de passe.
async function encryptBundle(json, pass) {
	const { subtle } = globalThis.crypto;
	const salt = crypto.getRandomValues(new Uint8Array(16));
	const iv = crypto.getRandomValues(new Uint8Array(12));
	const base = await subtle.importKey('raw', new TextEncoder().encode(pass), 'PBKDF2', false, ['deriveKey']);
	const key = await subtle.deriveKey(
		{ name: 'PBKDF2', salt, iterations: 200000, hash: 'SHA-256' },
		base,
		{ name: 'AES-GCM', length: 256 },
		false,
		['encrypt']
	);
	const data = await subtle.encrypt({ name: 'AES-GCM', iv }, key, new TextEncoder().encode(json));
	return { v: 1, exported_at: JSON.parse(json).exported_at, salt: b64(salt), iv: b64(iv), data: b64(new Uint8Array(data)) };
}

const remote = execSync('git remote get-url origin', { encoding: 'utf8' }).trim();
const repo = remote.replace(/\.git$/, '').split(/[/:]/).pop();
const owner = remote.replace(/\.git$/, '').split(/[/:]/).slice(-2, -1)[0];

console.log(`> Build pour /${repo}`);
execSync('npm run build', {
	stdio: 'inherit',
	env: { ...process.env, BASE_PATH: `/${repo}` }
});

// Dataset chiffré publié avec le site (--no-data pour l'ignorer)
if (!process.argv.includes('--no-data')) {
	const tmp = join(tmpdir(), 'spotmatt_bundle.json');
	console.log('> Export du dataset local...');
	execSync('uv run --no-sync python scripts/export_bundle.py \"' + tmp + '\"', { cwd: '..', stdio: 'inherit' });
	let pass = process.env.SPOTMATT_PASSPHRASE;
	if (!pass) {
		const rl = createInterface({ input: process.stdin, output: process.stdout });
		pass = await rl.question('Mot de passe de chiffrement du dataset : ');
		rl.close();
	}
	if (!pass) throw new Error('Mot de passe requis (ou utilise --no-data).');
	writeFileSync('build/dataset.enc', JSON.stringify(await encryptBundle(readFileSync(tmp, 'utf8'), pass)));
	rmSync(tmp);
}

console.log('> Publication sur la branche gh-pages...');
ghpages.publish('build', { dotfiles: true, message: 'Deploy PWA' }, (err) => {
	if (err) {
		console.error(err);
		process.exit(1);
	}
	console.log(`\nDéployé : https://${owner.toLowerCase()}.github.io/${repo}/`);
});
