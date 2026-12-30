import type {
	HiveTargetLibrary,
	PendingProfileApply,
	SortingProfileDetail,
	SortingProfileLibraryResponse,
	SortingProfileSummary
} from './types';

type JsonError = { detail?: string };

async function unwrap<T>(res: Response): Promise<T> {
	if (!res.ok) {
		const body = (await res.json().catch(() => null)) as JsonError | null;
		throw new Error(body?.detail ?? `HTTP ${res.status}`);
	}
	return (await res.json()) as T;
}

// Fast tier: local profiles + active sync state + target metadata (no Hive
// network). Targets come back with empty `profiles` — fill them via
// fetchTargetLibrary per target.
export async function fetchLocalLibrary(baseUrl: string): Promise<SortingProfileLibraryResponse> {
	const res = await fetch(`${baseUrl}/api/sorting-profiles/local`);
	return unwrap<SortingProfileLibraryResponse>(res);
}

// Hive tier: one target's profile summaries + assignment. Call per target in
// parallel so a slow target doesn't block the rest.
export async function fetchTargetLibrary(
	baseUrl: string,
	targetId: string
): Promise<HiveTargetLibrary> {
	const res = await fetch(
		`${baseUrl}/api/sorting-profiles/targets/${encodeURIComponent(targetId)}/library`
	);
	return unwrap<HiveTargetLibrary>(res);
}

// Lazy per-card metadata (name + counts) for a local profile. The fast /local
// endpoint omits these to avoid parsing the multi-MB file; fetch them per card.
export type LocalProfileMeta = {
	filename: string;
	name?: string | null;
	description?: string | null;
	profile_type?: string | null;
	rule_count?: number | null;
	category_count?: number | null;
	part_count?: number | null;
	artifact_hash?: string | null;
	error?: string | null;
};

export async function fetchLocalProfileMeta(
	baseUrl: string,
	filename: string
): Promise<LocalProfileMeta> {
	const res = await fetch(
		`${baseUrl}/api/sorting-profiles/local/${encodeURIComponent(filename)}/meta`
	);
	return unwrap<LocalProfileMeta>(res);
}

export async function fetchProfileDetail(
	baseUrl: string,
	targetId: string,
	profileId: string,
	versionId?: string | null
): Promise<SortingProfileDetail> {
	const url = new URL(
		`${baseUrl}/api/sorting-profiles/targets/${encodeURIComponent(targetId)}/profiles/${encodeURIComponent(profileId)}`
	);
	if (versionId) url.searchParams.set('version_id', versionId);
	const res = await fetch(url.toString());
	return unwrap<SortingProfileDetail>(res);
}

export type ApplyProfileResponse = {
	activation_error?: string | null;
	[key: string]: unknown;
};

// Puts a Hive profile's version in place. Choosing a different profile empties
// the bins' categories (they belong to the old profile's rules); a newer
// version of the profile already running keeps them (`keepBins`), since its
// rules keep their ids and the bins what is in them.
export async function applyProfile(
	baseUrl: string,
	request: Pick<
		PendingProfileApply,
		'target_id' | 'profile_id' | 'profile_name' | 'version_id' | 'version_number' | 'version_label'
	>,
	{ keepBins = false }: { keepBins?: boolean } = {}
): Promise<ApplyProfileResponse> {
	const res = await fetch(`${baseUrl}/api/sorting-profiles/apply`, {
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({
			target_id: request.target_id,
			profile_id: request.profile_id,
			profile_name: request.profile_name,
			version_id: request.version_id,
			version_number: request.version_number,
			version_label: request.version_label,
			reset_bin_categories: !keepBins
		})
	});
	return unwrap<ApplyProfileResponse>(res);
}

export async function applyLocalProfile(
	baseUrl: string,
	filename: string,
	mode: 'empty' | 'rules'
): Promise<ApplyProfileResponse> {
	const res = await fetch(`${baseUrl}/api/sorting-profiles/local/apply`, {
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({ filename, preassign_mode: mode })
	});
	return unwrap<ApplyProfileResponse>(res);
}

export async function activateAutoProfile(baseUrl: string): Promise<ApplyProfileResponse> {
	const res = await fetch(`${baseUrl}/api/sorting-profiles/auto`, { method: 'POST' });
	return unwrap<ApplyProfileResponse>(res);
}

export async function uploadLocalProfile(
	baseUrl: string,
	artifact: unknown,
	name?: string | null
): Promise<void> {
	const res = await fetch(`${baseUrl}/api/sorting-profiles/local/upload`, {
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({ artifact, name: name ?? null })
	});
	if (!res.ok) {
		const body = (await res.json().catch(() => null)) as JsonError | null;
		throw new Error(body?.detail ?? `HTTP ${res.status}`);
	}
}

export async function deleteLocalProfile(baseUrl: string, filename: string): Promise<void> {
	const res = await fetch(`${baseUrl}/api/sorting-profiles/local/${encodeURIComponent(filename)}`, {
		method: 'DELETE'
	});
	if (!res.ok) {
		const body = (await res.json().catch(() => null)) as JsonError | null;
		throw new Error(body?.detail ?? `HTTP ${res.status}`);
	}
}

// ─── Resort: a profile from what is in the exit bin ───────────────────────

export type ResortShape = {
	part_id: string;
	part_name: string | null;
	pieces: number;
	variants: { part_id: string; pieces: number }[];
	// A picture of a piece of it, when one was taken.
	preview_url: string | null;
	// Bounding box volume of one piece in mm³ and where it is from; null when
	// unknown.
	box_mm3: number | null;
	box_source: 'measured' | 'estimated' | 'unknown';
	large: boolean;
	// Volume of all its pieces in the exit bin, mm³ (0 when unknown).
	volume: number;
	// The plan's own choice: chosen, and the bin it gets.
	included: boolean;
	address: [number, number, number] | null;
	bin: string | null;
	bin_class: 'large' | 'small' | null;
};

export type ResortBin = {
	address: [number, number, number];
	// "l1-s4-b1": layer, section, bin.
	bin: string;
	bin_class: 'large' | 'small';
};

export type ResortPlan = {
	// 'bin': the exit bin's whole current content (no window, so no since).
	source: 'bin' | 'window';
	since: string | null;
	profile_name: string | null;
	new_profile_name: string;
	exited_pieces: number;
	identified_pieces: number;
	unidentified_pieces: number;
	// Shapes with fewer pieces are not chosen by the plan.
	min_pieces: number;
	// The bins that can be given out, in reading order (never the exit bin).
	bins: ResortBin[];
	can_make_profile: boolean;
	cannot_make_profile_because: string | null;
	// The most volume first.
	shapes: ResortShape[];
};

export type ResortAssignment = { part_id: string; address: [number, number, number] };

export type ResortResult = ApplyProfileResponse & {
	profile_name: string;
	web_url: string | null;
	shape_count: number;
	assigned_bins: number;
	pieces_with_a_bin: number;
	identified_pieces: number;
};

export async function fetchResortPlan(
	baseUrl: string,
	source: 'bin' | 'window' = 'window'
): Promise<ResortPlan> {
	const res = await fetch(`${baseUrl}/api/sorting-profiles/resort/plan?source=${source}`, {
		method: 'POST'
	});
	return unwrap<ResortPlan>(res);
}

// Shapes given the same bin share it.
export async function createResortProfile(
	baseUrl: string,
	assignments: ResortAssignment[],
	source: 'bin' | 'window' = 'window'
): Promise<ResortResult> {
	const res = await fetch(`${baseUrl}/api/sorting-profiles/resort`, {
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({ assignments, source })
	});
	return unwrap<ResortResult>(res);
}

export async function reloadRuntimeProfile(baseUrl: string): Promise<void> {
	const res = await fetch(`${baseUrl}/api/sorting-profiles/reload`, { method: 'POST' });
	if (!res.ok) {
		const body = (await res.json().catch(() => null)) as JsonError | null;
		throw new Error(body?.detail ?? `HTTP ${res.status}`);
	}
}

// ─── Pure helpers (no I/O) ─────────────────────────────────────────────────

import type { SortingProfileVersionSummary } from './types';

export function visibleVersions(detail: SortingProfileDetail): SortingProfileVersionSummary[] {
	return detail.is_owner ? detail.versions : detail.versions.filter((v) => v.is_published);
}

export function displayVersion(
	profile: SortingProfileSummary
): SortingProfileVersionSummary | null {
	return profile.latest_published_version ?? profile.latest_version;
}

export function targetWebUrl(target: HiveTargetLibrary): string | null {
	if (!target.url) return null;
	try {
		const url = new URL(target.url);
		if (url.pathname === '/api' || url.pathname.startsWith('/api/')) {
			url.pathname = url.pathname.replace(/^\/api(?=\/|$)/, '') || '/';
		}
		if ((url.hostname === 'localhost' || url.hostname === '127.0.0.1') && url.port === '8001') {
			url.port = '5174';
		}
		return url.toString();
	} catch {
		return target.url;
	}
}

export function sourceLabel(target: HiveTargetLibrary): string {
	return target.name || target.url || 'Unknown source';
}
