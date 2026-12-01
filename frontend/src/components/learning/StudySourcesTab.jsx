import { useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { learningService } from '../../services/learningService';

const FILE_BADGE = {
    pptx: 'border-[#D95D24]/60 bg-[#1B0E09] text-[#FF944D]',
    pdf: 'border-rose-500/40 bg-rose-950/30 text-rose-300',
    docx: 'border-sky-500/40 bg-sky-950/30 text-sky-300',
    md: 'border-emerald-500/40 bg-emerald-950/30 text-emerald-300',
    txt: 'border-[#F2EFE9]/20 bg-[#141210] text-[#A8A096]',
};

const formatBytes = (bytes) => {
    if (!bytes) return '0 B';
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
};

/**
 * Theory Study Folder tab inside RoadmapDetail.
 * Mirrors Code Folder: link a local Windows folder, drop .pptx/.pdf/.docx/.md/.txt files
 * straight into that folder, and ORBIT scans them automatically and takes grounded study notes
 * (saved in ORBIT and synced to Obsidian).
 */
const StudySourcesTab = ({
    roadmapId,
    folder = null,
    sources = [],
    notes = [],
    obsidianConfigured = false,
    onFolderLinked,
    onRefresh,
    onOpenObsidianNote,
    onError,
}) => {
    const [folderInput, setFolderInput] = useState(folder?.folder_path || '');
    const [isManualPathOpen, setIsManualPathOpen] = useState(false);
    const [pickingFolder, setPickingFolder] = useState(false);
    const [syncingFolder, setSyncingFolder] = useState(false);
    const [generatingId, setGeneratingId] = useState(null); // 'all' | docId | null
    const [statusMsg, setStatusMsg] = useState('');
    const [showFiles, setShowFiles] = useState(true);
    const [expandedNoteId, setExpandedNoteId] = useState(null);
    const [copiedId, setCopiedId] = useState(null);

    // Search across slides/PDFs in the linked study folder
    const [searchQuery, setSearchQuery] = useState('');
    const [searchResults, setSearchResults] = useState([]);
    const [searching, setSearching] = useState(false);
    const [searched, setSearched] = useState(false);

    const handleBrowseFolder = async () => {
        if (pickingFolder || syncingFolder) return;
        setPickingFolder(true);
        onError?.('');
        setStatusMsg('');
        try {
            const pickRes = await learningService.pickFolder(folder?.folder_path || folderInput || null);
            if (pickRes?.cancelled || !pickRes?.folder_path) return;
            setFolderInput(pickRes.folder_path);
            setSyncingFolder(true);
            const linked = await learningService.linkFolder(roadmapId, pickRes.folder_path);
            setIsManualPathOpen(false);
            if (linked?.sync?.friendly_summary) {
                setStatusMsg(linked.sync.friendly_summary.replace(/\*\*/g, ''));
            }
            await onFolderLinked?.();
        } catch (err) {
            onError?.(err.message || 'Could not link study folder.');
        } finally {
            setPickingFolder(false);
            setSyncingFolder(false);
        }
    };

    const handleLinkManualFolder = async (e) => {
        e.preventDefault();
        const trimmed = folderInput.trim();
        if (!trimmed || syncingFolder) return;
        setSyncingFolder(true);
        onError?.('');
        setStatusMsg('');
        try {
            const linked = await learningService.linkFolder(roadmapId, trimmed);
            setIsManualPathOpen(false);
            if (linked?.sync?.friendly_summary) {
                setStatusMsg(linked.sync.friendly_summary.replace(/\*\*/g, ''));
            }
            await onFolderLinked?.();
        } catch (err) {
            onError?.(err.message || 'Could not link study folder.');
        } finally {
            setSyncingFolder(false);
        }
    };

    const handleSyncFolder = async () => {
        if (syncingFolder) return;
        setSyncingFolder(true);
        onError?.('');
        setStatusMsg('');
        try {
            const res = await learningService.syncFolder(roadmapId);
            if (res?.friendly_summary) {
                setStatusMsg(res.friendly_summary.replace(/\*\*/g, ''));
            }
            await onRefresh?.();
        } catch (err) {
            onError?.(err.message || 'Could not sync study folder.');
        } finally {
            setSyncingFolder(false);
        }
    };

    const handleOpenFolder = async () => {
        onError?.('');
        try {
            await learningService.openFolderInExplorer(roadmapId);
        } catch (err) {
            onError?.(err.message || 'Could not open folder.');
        }
    };

    const handleUnlinkFolder = async () => {
        if (syncingFolder) return;
        setSyncingFolder(true);
        onError?.('');
        setStatusMsg('');
        try {
            await learningService.unlinkFolder(roadmapId);
            setFolderInput('');
            setSearchResults([]);
            setSearched(false);
            await onFolderLinked?.();
        } catch (err) {
            onError?.(err.message || 'Could not unlink folder.');
        } finally {
            setSyncingFolder(false);
        }
    };

    const handleGenerateNotes = async ({ docId = null } = {}) => {
        const key = docId ?? 'all';
        if (generatingId) return;
        setGeneratingId(key);
        setStatusMsg('');
        onError?.('');
        try {
            // Sync folder first so any newly dropped slides/PDFs are picked up automatically
            if (folder && docId === null) {
                await learningService.syncFolder(roadmapId);
            }
            const res = await learningService.generateSourceNotes(roadmapId, {
                docId,
                useAi: true,
                syncObsidian: true,
            });
            const count = res.generated_count ?? 0;
            const obs = res.obsidian_synced ?? 0;
            setStatusMsg(
                `Took ${count} study note${count === 1 ? '' : 's'}`
                + (obs > 0 ? ` · ${obs} synced to Obsidian` : '') + '.'
            );
            if (res.notes?.[0]?.id) {
                setExpandedNoteId(res.notes[0].id);
            }
            await onRefresh?.();
        } catch (err) {
            onError?.(err.message || 'Could not generate study notes.');
        } finally {
            setGeneratingId(null);
        }
    };

    const handleDeleteNote = async (noteId) => {
        onError?.('');
        try {
            await learningService.deleteStudyNote(noteId);
            if (expandedNoteId === noteId) setExpandedNoteId(null);
            await onRefresh?.();
        } catch (err) {
            onError?.(err.message || 'Could not delete note.');
        }
    };

    const handleCopyMarkdown = async (note) => {
        try {
            await navigator.clipboard.writeText(note.markdown || '');
            setCopiedId(note.id);
            setTimeout(() => setCopiedId((prev) => (prev === note.id ? null : prev)), 1500);
        } catch {
            // Clipboard optional
        }
    };

    const handleSearch = async (e) => {
        e.preventDefault();
        const q = searchQuery.trim();
        if (!q || searching) return;
        setSearching(true);
        setSearched(true);
        onError?.('');
        try {
            const hits = await learningService.searchSources(q, roadmapId, 5);
            setSearchResults(hits);
        } catch (err) {
            onError?.(err.message || 'Search failed.');
        } finally {
            setSearching(false);
        }
    };

    return (
        <div className="space-y-5">
            {/* Folder Connection Card — mirrors Code Folder UX */}
            {!folder ? (
                <div className="space-y-4 border border-[#F2EFE9]/12 bg-[#060606] p-5">
                    <p className="text-sm leading-relaxed text-[#A8A096]">
                        Link a local study folder for this theory subject. Just put your{' '}
                        <span className="text-[#F2EFE9]">.pptx</span>,{' '}
                        <span className="text-[#F2EFE9]">.pdf</span>,{' '}
                        <span className="text-[#F2EFE9]">.docx</span>,{' '}
                        <span className="text-[#F2EFE9]">.md</span>, or{' '}
                        <span className="text-[#F2EFE9]">.txt</span> files inside that folder — ORBIT scans them automatically and takes structured study notes.
                    </p>
                    <div className="flex flex-wrap items-center gap-3">
                        <button
                            type="button"
                            onClick={handleBrowseFolder}
                            disabled={pickingFolder || syncingFolder}
                            className="border border-[#D95D24] bg-[#D95D24] px-4 py-2 font-mono text-xs font-semibold text-[#060606] hover:bg-[#E86B30] disabled:opacity-45"
                        >
                            {pickingFolder ? 'Selecting…' : syncingFolder ? 'Syncing…' : 'Choose Study Folder'}
                        </button>
                        <button
                            type="button"
                            onClick={() => setIsManualPathOpen((v) => !v)}
                            className="font-mono text-xs text-[#8E867D] hover:text-[#F2EFE9]"
                        >
                            {isManualPathOpen ? 'Hide path input' : 'Enter path manually'}
                        </button>
                    </div>

                    {isManualPathOpen && (
                        <form onSubmit={handleLinkManualFolder} className="flex gap-2 pt-1">
                            <input
                                type="text"
                                value={folderInput}
                                onChange={(e) => setFolderInput(e.target.value)}
                                placeholder="D:\College\Cybersecurity_Slides"
                                className="flex-1 border border-[#F2EFE9]/16 bg-[#0A0908] px-3 py-2 font-mono text-xs text-[#F2EFE9] outline-none focus:border-[#D95D24]"
                            />
                            <button
                                type="submit"
                                disabled={!folderInput.trim() || syncingFolder}
                                className="border border-[#D95D24] px-3.5 py-2 font-mono text-xs text-[#FF944D] hover:bg-[#D95D24] hover:text-[#060606] disabled:opacity-45"
                            >
                                Link
                            </button>
                        </form>
                    )}
                </div>
            ) : (
                <div className="space-y-3 border border-[#F2EFE9]/12 bg-[#060606] p-4">
                    <div className="flex flex-wrap items-start justify-between gap-3">
                        <div className="min-w-0 flex-1">
                            <p className="font-mono text-[10px] uppercase tracking-wider text-[#D95D24]">
                                Linked Study Folder · Theory Mode
                            </p>
                            <p className="mt-1 truncate font-mono text-xs text-[#F2EFE9]" title={folder.folder_path}>
                                {folder.folder_path}
                            </p>
                            <p className="mt-1 font-mono text-[11px] text-[#7D756C]">
                                {sources.length} file{sources.length === 1 ? '' : 's'} detected (.pptx, .pdf, .docx, .md, .txt)
                                {notes.length > 0 ? ` · ${notes.length} note${notes.length === 1 ? '' : 's'}` : ''}
                            </p>
                        </div>

                        <div className="flex flex-wrap items-center gap-2 font-mono text-[11px]">
                            <button
                                type="button"
                                onClick={handleSyncFolder}
                                disabled={syncingFolder}
                                className="border border-[#F2EFE9]/16 px-2.5 py-1 text-[#F2EFE9] hover:border-[#D95D24] disabled:opacity-45"
                            >
                                {syncingFolder ? 'Syncing…' : 'Sync'}
                            </button>
                            <button
                                type="button"
                                onClick={handleOpenFolder}
                                className="border border-[#F2EFE9]/16 px-2.5 py-1 text-[#A8A096] hover:border-[#D95D24] hover:text-[#F2EFE9]"
                            >
                                Open Folder
                            </button>
                            <button
                                type="button"
                                onClick={handleBrowseFolder}
                                disabled={pickingFolder || syncingFolder}
                                className="border border-[#F2EFE9]/16 px-2.5 py-1 text-[#A8A096] hover:border-[#D95D24] hover:text-[#F2EFE9] disabled:opacity-45"
                            >
                                Change
                            </button>
                            <button
                                type="button"
                                onClick={handleUnlinkFolder}
                                disabled={syncingFolder}
                                className="px-2 py-1 text-[#6E675F] hover:text-rose-400"
                            >
                                Unlink
                            </button>
                        </div>
                    </div>

                    <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[#F2EFE9]/10 pt-3">
                        <p className="text-xs text-[#8E867D]">
                            Drop slides or PDFs into this folder, then sync or turn on{' '}
                            <span className="text-[#F2EFE9]">Learning Mode</span> to auto-take notes.
                        </p>
                        <button
                            type="button"
                            disabled={Boolean(generatingId) || sources.length === 0}
                            onClick={() => handleGenerateNotes({})}
                            className="shrink-0 border border-[#D95D24] bg-[#D95D24] px-3.5 py-1.5 font-mono text-xs font-semibold text-[#060606] hover:bg-[#E86B30] disabled:opacity-40"
                        >
                            {generatingId === 'all'
                                ? 'Taking Notes…'
                                : obsidianConfigured
                                    ? 'Take Notes & Sync Obsidian'
                                    : 'Take Study Notes'}
                        </button>
                    </div>
                </div>
            )}

            {statusMsg && (
                <div className="border border-[#D95D24]/45 bg-[#150D08] px-3.5 py-2 font-mono text-xs text-[#F2EFE9]">
                    {statusMsg}
                </div>
            )}

            {/* Detected Files Inside Linked Study Folder */}
            {sources.length > 0 && (
                <div className="space-y-2">
                    <button
                        type="button"
                        onClick={() => setShowFiles((v) => !v)}
                        className="flex items-center gap-2 font-mono text-[11px] uppercase tracking-wider text-[#8E867D] hover:text-[#F2EFE9]"
                    >
                        <span className="text-[#D95D24]">{showFiles ? '▾' : '▸'}</span>
                        <span>Study Files in Folder ({sources.length})</span>
                    </button>

                    {showFiles && (
                        <div className="divide-y divide-[#F2EFE9]/10 border border-[#F2EFE9]/12 bg-[#060606]">
                            {sources.map((doc) => {
                                const badge = FILE_BADGE[doc.file_type] || FILE_BADGE.txt;
                                const unitLabel = doc.file_type === 'pptx' ? 'slides' : doc.file_type === 'pdf' ? 'pages' : 'sections';
                                return (
                                    <div key={doc.id} className="px-4 py-3">
                                        <div className="flex items-start justify-between gap-3">
                                            <div className="min-w-0 flex-1">
                                                <div className="flex flex-wrap items-center gap-2">
                                                    <span className={`border px-1.5 py-0.5 font-mono text-[10px] uppercase ${badge}`}>
                                                        {doc.file_type}
                                                    </span>
                                                    <span className="truncate text-sm font-medium text-[#F2EFE9]">
                                                        {doc.rel_path || doc.filename}
                                                    </span>
                                                    <span className="font-mono text-[10px] text-[#7D756C]">
                                                        {doc.section_count} {unitLabel} · {formatBytes(doc.file_size)}
                                                    </span>
                                                </div>
                                                {doc.matched_topics?.length > 0 && (
                                                    <div className="mt-2 flex flex-wrap gap-1.5">
                                                        {doc.matched_topics.slice(0, 4).map((mt) => (
                                                            <span
                                                                key={mt.topic_id}
                                                                className="border border-[#F2EFE9]/12 bg-[#0E0D0C] px-2 py-0.5 font-mono text-[10px] text-[#A8A096]"
                                                            >
                                                                {mt.topic_name}
                                                            </span>
                                                        ))}
                                                        {doc.matched_topics.length > 4 && (
                                                            <span className="font-mono text-[10px] text-[#6E675F]">
                                                                +{doc.matched_topics.length - 4} more
                                                            </span>
                                                        )}
                                                    </div>
                                                )}
                                            </div>

                                            <button
                                                type="button"
                                                disabled={Boolean(generatingId)}
                                                onClick={() => handleGenerateNotes({ docId: doc.id })}
                                                className="shrink-0 border border-[#F2EFE9]/16 px-2.5 py-1 font-mono text-[11px] text-[#F2EFE9] hover:border-[#D95D24] hover:text-[#FF944D] disabled:opacity-45"
                                            >
                                                {generatingId === doc.id ? 'Taking Notes…' : 'Take Notes'}
                                            </button>
                                        </div>
                                    </div>
                                );
                            })}
                        </div>
                    )}
                </div>
            )}

            {/* Search Slides & PDFs */}
            {sources.length > 0 && (
                <div className="space-y-2.5 border border-[#F2EFE9]/12 bg-[#060606] p-4">
                    <p className="font-mono text-[11px] uppercase tracking-wider text-[#8E867D]">
                        Search Your Slides & PDFs
                    </p>
                    <form onSubmit={handleSearch} className="flex gap-2">
                        <input
                            type="text"
                            value={searchQuery}
                            onChange={(e) => setSearchQuery(e.target.value)}
                            placeholder="e.g. SQL injection, MITM attack, Zero Trust…"
                            className="flex-1 border border-[#F2EFE9]/16 bg-[#0A0908] px-3 py-1.5 font-mono text-xs text-[#F2EFE9] outline-none focus:border-[#D95D24]"
                        />
                        <button
                            type="submit"
                            disabled={searching}
                            className="border border-[#F2EFE9]/16 px-3.5 py-1.5 font-mono text-xs text-[#F2EFE9] hover:border-[#D95D24] disabled:opacity-45"
                        >
                            {searching ? 'Searching…' : 'Search'}
                        </button>
                    </form>
                    {searched && searchResults.length === 0 && !searching && (
                        <p className="font-mono text-xs text-[#6E675F]">No matching slide or page excerpts found.</p>
                    )}
                    {searchResults.length > 0 && (
                        <div className="space-y-2 pt-1">
                            {searchResults.map((hit) => (
                                <div key={hit.chunk_id} className="border border-[#F2EFE9]/10 bg-[#0A0908] p-3">
                                    <p className="font-mono text-[11px] text-[#D95D24]">
                                        {hit.filename} · {hit.section_label}
                                    </p>
                                    <p className="mt-1 whitespace-pre-wrap text-xs leading-relaxed text-[#C9C2B9]">
                                        {hit.snippet}
                                    </p>
                                </div>
                            ))}
                        </div>
                    )}
                </div>
            )}

            {/* Generated Study Notes */}
            {(notes.length > 0 || folder) && (
                <div className="space-y-2.5">
                    <p className="font-mono text-[11px] uppercase tracking-wider text-[#8E867D]">
                        Study Notes ({notes.length})
                    </p>
                    {notes.length === 0 ? (
                        <div className="border border-[#F2EFE9]/10 bg-[#060606] px-4 py-6 text-center">
                            <p className="text-xs text-[#8E867D]">
                                {sources.length > 0
                                    ? 'Click "Take Study Notes" above to generate grounded notes from your folder files.'
                                    : 'No .pptx, .pdf, .docx, .md, or .txt files found in the linked folder yet. Drop files in and click Sync.'}
                            </p>
                        </div>
                    ) : (
                        <div className="divide-y divide-[#F2EFE9]/10 border border-[#F2EFE9]/12 bg-[#060606]">
                            {notes.map((note) => {
                                const isOpen = expandedNoteId === note.id;
                                return (
                                    <div key={note.id}>
                                        <div className="flex items-center justify-between gap-3 px-4 py-3 hover:bg-[#0E0D0C]">
                                            <button
                                                type="button"
                                                onClick={() => setExpandedNoteId(isOpen ? null : note.id)}
                                                className="flex min-w-0 flex-1 items-center gap-2.5 text-left"
                                            >
                                                <span className="font-mono text-[10px] text-[#D95D24]">
                                                    {isOpen ? '▾' : '▸'}
                                                </span>
                                                <div className="min-w-0 flex-1">
                                                    <p className="truncate text-sm font-medium text-[#F2EFE9]">
                                                        {note.title}
                                                    </p>
                                                    <p className="truncate font-mono text-[10px] text-[#7D756C]">
                                                        {note.module ? `${note.module} · ` : ''}
                                                        {note.used_ai ? 'AI Notes' : 'Extracted Notes'}
                                                        {note.obsidian_rel_path ? ' · Synced to Obsidian' : ''}
                                                    </p>
                                                </div>
                                            </button>
                                            <div className="flex shrink-0 items-center gap-2">
                                                <button
                                                    type="button"
                                                    onClick={() => handleCopyMarkdown(note)}
                                                    className="border border-[#F2EFE9]/14 px-2 py-0.5 font-mono text-[10px] text-[#A8A096] hover:border-[#D95D24] hover:text-[#F2EFE9]"
                                                >
                                                    {copiedId === note.id ? 'Copied' : 'Copy MD'}
                                                </button>
                                                {note.obsidian_rel_path && (
                                                    <button
                                                        type="button"
                                                        onClick={() => onOpenObsidianNote?.(note.obsidian_rel_path)}
                                                        className="border border-[#D95D24]/50 px-2 py-0.5 font-mono text-[10px] text-[#FF944D] hover:bg-[#D95D24] hover:text-[#060606]"
                                                    >
                                                        Obsidian
                                                    </button>
                                                )}
                                                <button
                                                    type="button"
                                                    onClick={() => handleDeleteNote(note.id)}
                                                    className="px-1.5 py-0.5 font-mono text-xs text-[#5C564F] hover:text-[#D95D24]"
                                                    title="Delete study note"
                                                >
                                                    ×
                                                </button>
                                            </div>
                                        </div>
                                        {isOpen && (
                                            <div className="border-t border-[#F2EFE9]/10 bg-[#0A0908] px-5 py-4 text-xs leading-relaxed text-[#E5DFD6]">
                                                <div className="prose prose-invert prose-sm max-w-none space-y-2 [&_h2]:mt-3 [&_h2]:font-mono [&_h2]:text-xs [&_h2]:font-semibold [&_h2]:uppercase [&_h2]:tracking-wider [&_h2]:text-[#FF944D] [&_h3]:mt-3 [&_h3]:font-mono [&_h3]:text-[11px] [&_h3]:text-[#A8A096] [&_ul]:list-disc [&_ul]:pl-5 [&_li]:my-1 [&_blockquote]:border-l-2 [&_blockquote]:border-[#D95D24]/60 [&_blockquote]:pl-3 [&_blockquote]:text-[#C9C2B9] [&_code]:bg-[#161412] [&_code]:px-1 [&_code]:font-mono [&_code]:text-[11px]">
                                                    <ReactMarkdown remarkPlugins={[remarkGfm]}>
                                                        {note.markdown || ''}
                                                    </ReactMarkdown>
                                                </div>
                                            </div>
                                        )}
                                    </div>
                                );
                            })}
                        </div>
                    )}
                </div>
            )}
        </div>
    );
};

export default StudySourcesTab;
