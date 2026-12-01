import { useEffect, useState } from 'react';
import { BookOpen, ExternalLink, FolderOpen, Play, RefreshCw, Square } from 'lucide-react';
import { learningService } from '../../services/learningService';
import { useAppData } from '../../context/AppDataContext';

/**
 * Compact control strip for:
 * 1. Learning Mode (ON/OFF study session — also controllable via Chat, Voice, and Live Mode)
 * 2. Obsidian Vault connection & one-click code-to-note sync
 */
export default function ObsidianLearningBar({ roadmaps = [], onChanged }) {
    const { revision, refresh } = useAppData();
    const [modeState, setModeState] = useState(null);
    const [obsState, setObsState] = useState(null);
    const [selectedRoadmapId, setSelectedRoadmapId] = useState('');
    const [busyMode, setBusyMode] = useState(false);
    const [busyObs, setBusyObs] = useState(false);
    const [manualVaultOpen, setManualVaultOpen] = useState(false);
    const [vaultInput, setVaultInput] = useState('');
    const [showNotes, setShowNotes] = useState(false);
    const [banner, setBanner] = useState('');
    const [error, setError] = useState('');

    useEffect(() => {
        let cancelled = false;
        Promise.all([
            learningService.getLearningMode(),
            learningService.getObsidianStatus(),
        ])
            .then(([modeRes, obsRes]) => {
                if (cancelled) return;
                setModeState(modeRes);
                setObsState(obsRes);
                if (obsRes?.vault_path) setVaultInput(obsRes.vault_path);
            })
            .catch(() => {});
        return () => {
            cancelled = true;
        };
    }, [revision]);

    const reloadBar = async () => {
        try {
            const [modeRes, obsRes] = await Promise.all([
                learningService.getLearningMode(),
                learningService.getObsidianStatus(),
            ]);
            setModeState(modeRes);
            setObsState(obsRes);
            if (obsRes?.vault_path) setVaultInput(obsRes.vault_path);
        } catch {
            // ignore transient reload errors
        }
    };

    const handleToggleMode = async () => {
        if (busyMode) return;
        setBusyMode(true);
        setError('');
        setBanner('');
        try {
            if (modeState?.active) {
                const res = await learningService.stopLearningMode({ generateNotes: true, useAi: true });
                setModeState(res);
                setBanner(res.message || 'Learning Mode turned OFF.');
            } else {
                const rmId = selectedRoadmapId ? Number(selectedRoadmapId) : null;
                const res = await learningService.startLearningMode({ roadmapId: rmId });
                setModeState(res);
                setBanner(res.message || 'Learning Mode turned ON.');
            }
            await reloadBar();
            refresh();
            onChanged?.();
            window.dispatchEvent(new CustomEvent('orbit:refresh', { detail: { sections: ['learning'] } }));
        } catch (err) {
            setError(err.message || 'Could not toggle Learning Mode.');
        } finally {
            setBusyMode(false);
        }
    };

    const handleSyncNow = async () => {
        if (busyMode || busyObs) return;
        setBusyObs(true);
        setError('');
        setBanner('');
        try {
            const res = await learningService.syncLearningMode({ force: false, useAi: true });
            setBanner(res.message || 'Synced code updates to Obsidian.');
            await reloadBar();
            refresh();
            onChanged?.();
        } catch (err) {
            setError(err.message || 'Sync failed.');
        } finally {
            setBusyObs(false);
        }
    };

    const handleBrowseVault = async () => {
        if (busyObs) return;
        setBusyObs(true);
        setError('');
        setBanner('');
        try {
            const picked = await learningService.pickFolder(obsState?.vault_path || null);
            if (picked?.cancelled || !picked?.folder_path) return;
            const cfg = await learningService.setObsidianVault(picked.folder_path, 'Learning', true);
            setObsState(cfg);
            setVaultInput(cfg.vault_path || picked.folder_path);
            setManualVaultOpen(false);
            setBanner(`Linked Obsidian vault "${cfg.vault_name}" and organized roadmap indexes.`);
            await reloadBar();
            refresh();
        } catch (err) {
            setError(err.message || 'Could not link Obsidian vault.');
        } finally {
            setBusyObs(false);
        }
    };

    const handleManualVaultSubmit = async (e) => {
        e.preventDefault();
        const trimmed = vaultInput.trim();
        if (!trimmed || busyObs) return;
        setBusyObs(true);
        setError('');
        setBanner('');
        try {
            const cfg = await learningService.setObsidianVault(trimmed, 'Learning', true);
            setObsState(cfg);
            setManualVaultOpen(false);
            setBanner(`Linked Obsidian vault "${cfg.vault_name}".`);
            await reloadBar();
            refresh();
        } catch (err) {
            setError(err.message || 'Could not link Obsidian vault.');
        } finally {
            setBusyObs(false);
        }
    };

    const handleToggleAutoIdle = async () => {
        if (busyObs || !obsState?.configured) return;
        setBusyObs(true);
        setError('');
        try {
            const nextVal = !obsState.auto_idle_generate;
            const cfg = await learningService.patchObsidianPrefs({ auto_idle_generate: nextVal });
            setObsState(cfg);
        } catch (err) {
            setError(err.message || 'Could not update Obsidian setting.');
        } finally {
            setBusyObs(false);
        }
    };

    const handleUnlinkVault = async () => {
        if (busyObs) return;
        setBusyObs(true);
        setError('');
        try {
            const cfg = await learningService.unlinkObsidianVault();
            setObsState(cfg);
            setVaultInput('');
            setShowNotes(false);
            setBanner('Unlinked Obsidian vault.');
            await reloadBar();
        } catch (err) {
            setError(err.message || 'Could not unlink vault.');
        } finally {
            setBusyObs(false);
        }
    };

    const handleOpenObsidian = async (relNotePath = null) => {
        try {
            await learningService.openInObsidian(relNotePath);
        } catch (err) {
            setError(err.message || 'Could not open Obsidian.');
        }
    };

    const isActive = Boolean(modeState?.active);
    const obsLinked = Boolean(obsState?.configured && obsState?.vault_exists);
    const linkedRoadmaps = roadmaps.filter((r) => Boolean(r.folderLink));
    const notesList = obsState?.notes || [];

    return (
        <div className="space-y-3">
            <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                {/* Panel 1: Learning Mode ON / OFF */}
                <div
                    className={`border p-4 transition-colors ${
                        isActive
                            ? 'border-[#D95D24] bg-[#130C08]'
                            : 'border-[#F2EFE9]/12 bg-[#0A0908]'
                    }`}
                >
                    <div className="flex items-start justify-between gap-3">
                        <div className="min-w-0">
                            <div className="flex items-center gap-2">
                                <span
                                    className={`h-2 w-2 shrink-0 rounded-full ${
                                        isActive ? 'animate-pulse bg-[#D95D24]' : 'bg-[#5C564F]'
                                    }`}
                                />
                                <h3 className="font-mono text-xs font-semibold uppercase tracking-[0.14em] text-[#F2EFE9]">
                                    Learning Mode {isActive ? '· ON' : '· OFF'}
                                </h3>
                            </div>
                            <p className="mt-1 text-xs text-[#8E867D]">
                                {isActive
                                    ? `${modeState.roadmap_name || 'All linked folders'} · ${modeState.elapsed_minutes ?? 0}m · ${(modeState.touched_files || []).length} edited · ${(modeState.generated_notes || []).length} note(s)`
                                    : 'Turn ON via chat, voice, Live Mode, or here to track code edits & generate Obsidian notes.'}
                            </p>
                        </div>

                        <button
                            type="button"
                            onClick={handleToggleMode}
                            disabled={busyMode}
                            className={`flex shrink-0 items-center gap-1.5 border px-3 py-1.5 font-mono text-[11px] font-semibold transition-colors disabled:opacity-50 ${
                                isActive
                                    ? 'border-[#D95D24] bg-[#D95D24] text-[#060606] hover:bg-[#E86B30]'
                                    : 'border-[#D95D24]/70 bg-[#D95D24]/15 text-[#F2EFE9] hover:bg-[#D95D24] hover:text-[#060606]'
                            }`}
                        >
                            {isActive ? <Square size={11} /> : <Play size={11} />}
                            <span>{busyMode ? 'Working…' : isActive ? 'Turn OFF & Sync' : 'Turn ON'}</span>
                        </button>
                    </div>

                    <div className="mt-3 flex flex-wrap items-center gap-2">
                        {!isActive && linkedRoadmaps.length > 0 && (
                            <select
                                value={selectedRoadmapId}
                                onChange={(e) => setSelectedRoadmapId(e.target.value)}
                                aria-label="Scope Learning Mode to roadmap"
                                className="border border-[#F2EFE9]/14 bg-[#060606] px-2.5 py-1 font-mono text-[11px] text-[#CFC9BF] outline-none focus:border-[#D95D24]"
                            >
                                <option value="">All linked folders ({linkedRoadmaps.length})</option>
                                {linkedRoadmaps.map((rm) => (
                                    <option key={rm.id} value={rm.id}>
                                        {rm.name}
                                    </option>
                                ))}
                            </select>
                        )}
                        {isActive && (
                            <button
                                type="button"
                                onClick={handleSyncNow}
                                disabled={busyObs || busyMode}
                                className="flex items-center gap-1.5 border border-[#F2EFE9]/18 bg-[#060606] px-2.5 py-1 font-mono text-[11px] text-[#CFC9BF] hover:border-[#D95D24] hover:text-[#F2EFE9] disabled:opacity-40"
                            >
                                <RefreshCw size={11} className={busyObs ? 'animate-spin' : ''} />
                                <span>{busyObs ? 'Generating…' : 'Check & Generate Now'}</span>
                            </button>
                        )}
                    </div>
                </div>

                {/* Panel 2: Obsidian Vault Connection */}
                <div className="border border-[#F2EFE9]/12 bg-[#0A0908] p-4">
                    <div className="flex items-start justify-between gap-3">
                        <div className="min-w-0">
                            <div className="flex items-center gap-2">
                                <BookOpen size={13} className={obsLinked ? 'text-[#D95D24]' : 'text-[#7D756C]'} />
                                <h3 className="font-mono text-xs font-semibold uppercase tracking-[0.14em] text-[#F2EFE9]">
                                    Obsidian Vault
                                </h3>
                                {obsLinked && (
                                    <span className="font-mono text-[10px] text-[#8E867D]">
                                        · {notesList.length} synced
                                    </span>
                                )}
                            </div>
                            <p
                                className="mt-1 truncate font-mono text-[11px] text-[#8E867D]"
                                title={obsState?.vault_path || ''}
                            >
                                {obsLinked
                                    ? `${obsState.vault_name} / ${obsState.subfolder}`
                                    : 'Link your local Obsidian vault folder so ORBIT generates notes from your code.'}
                            </p>
                        </div>

                        {!obsLinked ? (
                            <div className="flex shrink-0 items-center gap-1.5">
                                <button
                                    type="button"
                                    onClick={handleBrowseVault}
                                    disabled={busyObs}
                                    className="flex items-center gap-1.5 border border-[#D95D24]/70 bg-[#D95D24]/15 px-3 py-1.5 font-mono text-[11px] font-semibold text-[#F2EFE9] hover:bg-[#D95D24] hover:text-[#060606] disabled:opacity-40"
                                >
                                    <FolderOpen size={11} />
                                    <span>{busyObs ? 'Opening…' : 'Pick Vault'}</span>
                                </button>
                            </div>
                        ) : (
                            <div className="flex shrink-0 items-center gap-1.5 font-mono text-[11px]">
                                <button
                                    type="button"
                                    onClick={handleSyncNow}
                                    disabled={busyObs}
                                    className="border border-[#D95D24]/60 px-2.5 py-1 text-[#E87D42] hover:bg-[#D95D24] hover:text-[#060606] disabled:opacity-40"
                                >
                                    {busyObs ? 'Syncing…' : 'Sync'}
                                </button>
                                <button
                                    type="button"
                                    onClick={() => handleOpenObsidian(null)}
                                    title="Open Vault in Obsidian"
                                    className="flex items-center gap-1 border border-[#F2EFE9]/16 px-2 py-1 text-[#CFC9BF] hover:border-[#D95D24] hover:text-[#F2EFE9]"
                                >
                                    <ExternalLink size={11} />
                                    <span>Open</span>
                                </button>
                            </div>
                        )}
                    </div>

                    {!obsLinked ? (
                        <div className="mt-2.5">
                            {!manualVaultOpen ? (
                                <button
                                    type="button"
                                    onClick={() => setManualVaultOpen(true)}
                                    className="font-mono text-[10px] text-[#7D756C] underline hover:text-[#CFC9BF]"
                                >
                                    or paste vault folder path manually
                                </button>
                            ) : (
                                <form onSubmit={handleManualVaultSubmit} className="mt-1 flex gap-2">
                                    <input
                                        type="text"
                                        value={vaultInput}
                                        onChange={(e) => setVaultInput(e.target.value)}
                                        placeholder="C:\Users\...\Documents\My Notes"
                                        className="min-w-0 flex-1 border border-[#F2EFE9]/14 bg-[#060606] px-2.5 py-1 font-mono text-[11px] text-[#F2EFE9] outline-none focus:border-[#D95D24]"
                                        autoFocus
                                    />
                                    <button
                                        type="submit"
                                        disabled={!vaultInput.trim() || busyObs}
                                        className="border border-[#D95D24] bg-[#D95D24] px-3 py-1 font-mono text-[11px] font-semibold text-[#060606] disabled:opacity-40"
                                    >
                                        Link
                                    </button>
                                </form>
                            )}
                        </div>
                    ) : (
                        <div className="mt-3 flex flex-wrap items-center justify-between gap-2 font-mono text-[10px] text-[#8E867D]">
                            <label className="flex cursor-pointer items-center gap-1.5 select-none hover:text-[#F2EFE9]">
                                <input
                                    type="checkbox"
                                    checked={Boolean(obsState.auto_idle_generate)}
                                    onChange={handleToggleAutoIdle}
                                    className="accent-[#D95D24]"
                                />
                                <span>Auto-generate after 45s idle in Learning Mode</span>
                            </label>

                            <div className="flex items-center gap-3">
                                {notesList.length > 0 && (
                                    <button
                                        type="button"
                                        onClick={() => setShowNotes((v) => !v)}
                                        className="text-[#CFC9BF] hover:text-[#D95D24]"
                                    >
                                        {showNotes ? '▾ Hide notes' : `▸ Notes (${notesList.length})`}
                                    </button>
                                )}
                                <button
                                    type="button"
                                    onClick={handleUnlinkVault}
                                    className="text-[#6E675F] hover:text-[#D95D24]"
                                >
                                    Unlink
                                </button>
                            </div>
                        </div>
                    )}
                </div>
            </div>

            {showNotes && notesList.length > 0 && (
                <div className="border border-[#F2EFE9]/10 bg-[#070606] p-3">
                    <div className="flex flex-wrap gap-2">
                        {notesList.slice(0, 16).map((note) => (
                            <button
                                key={note.id}
                                type="button"
                                onClick={() => handleOpenObsidian(note.rel_note_path)}
                                title={`Open ${note.rel_note_path} in Obsidian`}
                                className="flex items-center gap-1.5 border border-[#F2EFE9]/12 bg-[#0D0C0B] px-2.5 py-1 font-mono text-[11px] text-[#CFC9BF] transition-colors hover:border-[#D95D24] hover:text-[#F2EFE9]"
                            >
                                <span>{note.topic_name || note.rel_note_path.split('/').pop()?.replace(/\.md$/i, '')}</span>
                                <ExternalLink size={10} className="text-[#D95D24]" />
                            </button>
                        ))}
                    </div>
                </div>
            )}

            {banner && (
                <div className="flex items-center justify-between gap-3 border border-[#D95D24]/45 bg-[#130C08] px-3.5 py-2 text-xs text-[#F2EFE9]">
                    <span>{banner.replace(/\*\*/g, '')}</span>
                    <button
                        type="button"
                        onClick={() => setBanner('')}
                        className="font-mono text-[#8E867D] hover:text-[#F2EFE9]"
                    >
                        ×
                    </button>
                </div>
            )}

            {error && (
                <div className="border border-[#D95D24]/60 bg-[#1B0E09] px-3.5 py-2 font-mono text-xs text-[#F2EFE9]">
                    {error}
                </div>
            )}
        </div>
    );
}
