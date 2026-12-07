// A configured exit bin is the machine's discard, and is called "Exit Bin"
// wherever a piece's destination is shown.
import { getBackendHttpBase } from '$lib/backend';

type Address = { layer_index: number; section_index: number; bin_index: number };

const FRESH_MS = 5000;

let exit = $state<Address | null>(null);
let loadedBase: string | null = null;
let loadedAt = 0;

export const exitBinStore = {
	/** Reads which bin is the exit bin; cheap to call from every list row. */
	load(base: string = getBackendHttpBase()): void {
		if (base === loadedBase && Date.now() - loadedAt < FRESH_MS) return;
		loadedBase = base;
		loadedAt = Date.now();
		fetch(`${base}/api/bins/exit`)
			.then((res) => (res.ok ? res.json() : null))
			.then((data) => {
				if (data && base === loadedBase) exit = data.exit_bin ?? null;
			})
			.catch(() => {
				loadedAt = 0;
			});
	},

	/** What a piece that went into no bin of its own went into. */
	get name(): string {
		return exit ? 'Exit Bin' : 'Discard bin';
	},

	/** Whether this address (counted from 0) is the exit bin. */
	is(layer: unknown, section: unknown, bin: unknown): boolean {
		return (
			exit !== null &&
			exit.layer_index === Number(layer) &&
			exit.section_index === Number(section) &&
			exit.bin_index === Number(bin)
		);
	},

	/** A destination as it is shown: counted from 1, like the Bins page. */
	label(layer: unknown, section: unknown, bin: unknown): string {
		if (this.is(layer, section, bin)) return 'Exit Bin';
		return `L${Number(layer) + 1} · S${Number(section) + 1} · B${Number(bin) + 1}`;
	}
};
