import { useState, useEffect } from 'react';
import { createPortal } from 'react-dom';
import { motion } from 'framer-motion';
import { learningService } from '../../services/learningService';
import { useAppData } from '../../context/AppDataContext';
import { useTheme } from '../../context/AuthContext';

const NEXT_STATUS = {
    not_started: 'learning',
    learning: 'completed',
    completed: 'not_started',
    on_hold: 'learning',
};

const STATUS_STYLE = {
    not_started: { symbol: '○', label: 'To do', cls: 'text-[#7D756C] border-[#F2EFE9]/14' },
    learning: { symbol: '◐', label: 'Learning', cls: 'text-[#E87D42] border-[#D95D24]/55 bg-[#190F09]' },
    completed: { symbol: '●', label: 'Done', cls: 'text-[#060606] border-[#D95D24] bg-[#D95D24] font-semibold' },
    on_hold: { symbol: '—', label: 'Paused', cls: 'text-[#8E867D] border-[#F2EFE9]/14' },
};

/**
 * Calm, spacious centered pop-up for inspecting and updating a Learning Roadmap.
 */
const RoadmapDetail = ({ roadmap, onClose, onChanged }) => {
    const { revision } = useAppData();
    const { theme } = useTheme();
    const [detail, setDetail] = useState(roadmap);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');
    const [busy, setBusy] = useState(false);

    // Inline rename
    const [isRenaming, setIsRenaming] = useState(false);
    const [draftName, setDraftName] = useState('');

    // Add topics form
    const [isAdding, setIsAdding] = useState(false);
    const [newName, setNewName] = useState('');
    const [collapsedModules, setCollapsedModules] = useState({});

    useEffect(() => {
        let cancelled = false;
        learningService.getRoadmap(roadmap.id)
            .then((data) => {
                if (!cancelled) {
                    setDetail(data);
                    setLoading(false);
                }
            })
            .catch((loadError) => {
                if (!cancelled) {
                    setError(loadError.message || 'Could not load this roadmap.');
                    setLoading(false);
                }
            });
        return () => { cancelled = true; };
    }, [roadmap.id, revision]);

    useEffect(() => {
        const handleKey = (e) => {
            if (e.key === 'Escape') {
                e.stopPropagation();
                onClose?.();
            }
        };
        window.addEventListener('keydown', handleKey);
        return () => window.removeEventListener('keydown', handleKey);
    }, [onClose]);

    const reload = async () => {
        const data = await learningService.getRoadmap(roadmap.id);
        setDetail(data);
        onChanged?.();
    };

    const handleRename = async () => {
        const name = draftName.trim();
        if (!name || name === detail.name || busy) {
            setIsRenaming(false);
            return;
        }
        setBusy(true);
        try {
            const updated = await learningService.updateRoadmap(detail.id, { name });
            setDetail((current) => ({ ...current, ...updated }));
            setIsRenaming(false);
            onChanged?.();
        } catch (renameError) {
            setError(renameError.message);
        } finally {
            setBusy(false);
        }
    };

    const handleStatus = async (topic, status) => {
        if (busy) return;
        setBusy(true);
        setError('');
        try {
            await learningService.updateTopic(topic.id, { status });
            await reload();
        } catch (statusError) {
            setError(statusError.message);
        } finally {
            setBusy(false);
        }
    };

    const handleDeleteTopic = async (topic) => {
        if (busy) return;
        setBusy(true);
        setError('');
        try {
            await learningService.deleteTopic(topic.id);
            await reload();
        } catch (deleteError) {
            setError(deleteError.message);
        } finally {
            setBusy(false);
        }
    };

    const handleAddTopic = async (e) => {
        e.preventDefault();
        const raw = newName.trim();
        if (!raw || busy) return;
        setBusy(true);
        setError('');
        try {
            const lines = raw.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
            if (lines.length > 1) {
                await learningService.bulkCreateTopics(detail.id, { raw_text: raw, priority: 2 });
            } else {
                await learningService.createTopic({
                    roadmap_id: detail.id,
                    roadmapId: detail.id,
                    name: raw,
                    priority: 2,
                });
            }
            setNewName('');
            setIsAdding(false);
            await reload();
        } catch (addError) {
            setError(addError.message);
        } finally {
            setBusy(false);
        }
    };

    const topics = detail.topics ?? [];
    const completed = topics.filter((t) => t.status === 'completed').length;
    const percent = topics.length ? Math.round((completed / topics.length) * 100) : 0;

    // Group topics by module when any topic belongs to a module/section
    const hasModules = topics.some((t) => (t.module || '').trim().length > 0);
    const moduleGroups = [];
    if (hasModules) {
        const groupMap = new Map();
        for (const t of topics) {
            const key = (t.module || '').trim() || 'General';
            if (!groupMap.has(key)) {
                const group = { name: key, topics: [] };
                groupMap.set(key, group);
                moduleGroups.push(group);
            }
            groupMap.get(key).topics.push(t);
        }
    }

    const toggleModule = (modName) => {
        setCollapsedModules((prev) => ({ ...prev, [modName]: !prev[modName] }));
    };

    const renderTopicRow = (topic) => {
        const locked = !topic.available;
        const style = STATUS_STYLE[topic.status] || STATUS_STYLE.not_started;
        const nextStatus = NEXT_STATUS[topic.status] || 'learning';
        return (
            <div
                key={topic.id}
                className={`group flex items-center justify-between gap-3 px-4 py-3 transition-colors hover:bg-[#0E0D0C] ${
                    locked ? 'opacity-55' : ''
                }`}
            >
                <div className="flex min-w-0 flex-1 items-center gap-3.5">
                    <button
                        type="button"
                        disabled={busy || locked}
                        onClick={() => handleStatus(topic, nextStatus)}
                        title={locked ? 'Complete prerequisites first' : `Click to mark as ${nextStatus.replace('_', ' ')}`}
                        className={`shrink-0 border px-2 py-0.5 font-mono text-[11px] transition-colors disabled:cursor-not-allowed ${style.cls}`}
                    >
                        {style.symbol} {style.label}
                    </button>

                    <div className="min-w-0 flex-1">
                        <p className={`truncate text-sm ${topic.status === 'completed' ? 'line-through text-[#7D756C]' : 'text-[#F2EFE9]'}`}>
                            {topic.name}
                        </p>
                        {locked && topic.unmetPrerequisites?.length > 0 && (
                            <p className="mt-0.5 truncate font-mono text-[10px] text-[#7D756C]">
                                Requires: {topic.unmetPrerequisites.join(', ')}
                            </p>
                        )}
                    </div>
                </div>

                <button
                    type="button"
                    disabled={busy}
                    onClick={() => handleDeleteTopic(topic)}
                    className="shrink-0 px-1.5 py-0.5 font-mono text-xs text-[#5C564F] opacity-0 transition-opacity hover:text-[#D95D24] group-hover:opacity-100"
                    title="Delete topic"
                >
                    ×
                </button>
            </div>
        );
    };

    return createPortal(
        <div className={`app-theme-${theme}`}>
            <div
                role="dialog"
                aria-modal="true"
                className="fixed inset-0 z-[115] flex items-center justify-center p-3 sm:p-6"
            >
                <div
                    className="fixed inset-0 bg-black/80 backdrop-blur-[3px]"
                    onClick={onClose}
                />

                <motion.div
                    initial={{ opacity: 0, y: 12, scale: 0.985 }}
                    animate={{ opacity: 1, y: 0, scale: 1 }}
                    exit={{ opacity: 0, y: 8, scale: 0.985 }}
                    transition={{ duration: 0.18, ease: [0.22, 1, 0.36, 1] }}
                    className="ascii-frame relative z-10 flex max-h-[84dvh] w-full max-w-2xl flex-col overflow-hidden bg-[#0A0908] text-[#F2EFE9] shadow-[0_28px_90px_rgba(0,0,0,0.9)]"
                >
                    {/* Minimal Header */}
                    <div className="shrink-0 border-b border-[#F2EFE9]/10 px-6 py-5 sm:px-7">
                        <div className="flex items-start justify-between gap-4">
                            <div className="min-w-0 flex-1">
                                {isRenaming ? (
                                    <div className="flex items-center gap-2">
                                        <input
                                            type="text"
                                            value={draftName}
                                            onChange={(e) => setDraftName(e.target.value)}
                                            onKeyDown={(e) => {
                                                if (e.key === 'Enter') handleRename();
                                                if (e.key === 'Escape') setIsRenaming(false);
                                            }}
                                            className="w-full border border-[#D95D24] bg-[#060606] px-3 py-1.5 text-base font-medium text-[#F2EFE9] outline-none"
                                            autoFocus
                                            maxLength={120}
                                        />
                                        <button
                                            type="button"
                                            onClick={handleRename}
                                            className="border border-[#D95D24] bg-[#D95D24] px-3 py-1.5 font-mono text-xs font-semibold text-[#060606]"
                                        >
                                            Save
                                        </button>
                                    </div>
                                ) : (
                                    <div className="flex items-center gap-2.5">
                                        <h2 className="truncate text-lg font-medium text-[#F2EFE9]">
                                            {detail.name}
                                        </h2>
                                        <button
                                            type="button"
                                            onClick={() => {
                                                setDraftName(detail.name);
                                                setIsRenaming(true);
                                            }}
                                            className="font-mono text-[11px] text-[#6E675F] hover:text-[#F2EFE9]"
                                        >
                                            rename
                                        </button>
                                    </div>
                                )}

                                {/* Subtle progress bar */}
                                <div className="mt-3 flex items-center gap-3">
                                    <div className="h-[3px] flex-1 bg-[#F2EFE9]/10">
                                        <div
                                            className="h-full bg-[#D95D24] transition-all duration-300"
                                            style={{ width: `${percent}%` }}
                                        />
                                    </div>
                                    <span className="shrink-0 font-mono text-[11px] text-[#8E867D]">
                                        {completed}/{topics.length} · {percent}%
                                    </span>
                                </div>
                            </div>

                            <button
                                type="button"
                                onClick={onClose}
                                className="shrink-0 border border-[#F2EFE9]/14 px-3 py-1 font-mono text-xs text-[#8E867D] hover:border-[#D95D24] hover:text-[#F2EFE9]"
                            >
                                Close ×
                            </button>
                        </div>
                    </div>

                    {/* Body */}
                    <div className="min-h-0 flex-1 overflow-y-auto px-6 py-5 sm:px-7">
                        {error && (
                            <div className="mb-4 border border-[#D95D24]/60 bg-[#1B0E09] px-3.5 py-2.5 font-mono text-xs text-[#F2EFE9]">
                                {error}
                            </div>
                        )}

                        <div className="space-y-3">
                            {loading ? (
                                <p className="py-12 text-center font-mono text-xs text-[#7D756C]">
                                    Loading topics…
                                </p>
                            ) : topics.length === 0 ? (
                                <div className="py-12 text-center">
                                    <p className="text-sm text-[#8E867D]">No topics in this roadmap yet.</p>
                                    <p className="mt-1 text-xs text-[#5C564F]">
                                        Add one below to start tracking your progress.
                                    </p>
                                </div>
                            ) : hasModules ? (
                                <div className="space-y-3">
                                    {moduleGroups.map((group) => {
                                        const modDone = group.topics.filter((t) => t.status === 'completed').length;
                                        const isCollapsed = Boolean(collapsedModules[group.name]);
                                        return (
                                            <div
                                                key={group.name}
                                                className="border border-[#F2EFE9]/12 bg-[#060606]"
                                            >
                                                <button
                                                    type="button"
                                                    onClick={() => toggleModule(group.name)}
                                                    className="flex w-full items-center justify-between gap-3 border-b border-[#F2EFE9]/10 bg-[#0D0C0B] px-4 py-2.5 text-left transition-colors hover:bg-[#141210]"
                                                >
                                                    <div className="flex min-w-0 items-center gap-2.5">
                                                        <span className="font-mono text-[10px] text-[#D95D24]">
                                                            {isCollapsed ? '▸' : '▾'}
                                                        </span>
                                                        <span className="truncate font-mono text-xs font-semibold tracking-wide text-[#F2EFE9]">
                                                            {group.name}
                                                        </span>
                                                    </div>
                                                    <span className="shrink-0 font-mono text-[11px] text-[#8E867D]">
                                                        {modDone}/{group.topics.length}
                                                    </span>
                                                </button>
                                                {!isCollapsed && (
                                                    <div className="divide-y divide-[#F2EFE9]/10">
                                                        {group.topics.map(renderTopicRow)}
                                                    </div>
                                                )}
                                            </div>
                                        );
                                    })}
                                </div>
                            ) : (
                                <div className="divide-y divide-[#F2EFE9]/10 border border-[#F2EFE9]/12 bg-[#060606]">
                                    {topics.map(renderTopicRow)}
                                </div>
                            )}
                        </div>
                    </div>

                    {/* Minimal Footer for Adding Topics */}
                    <div className="shrink-0 border-t border-[#F2EFE9]/10 px-6 py-4 sm:px-7">
                        {isAdding ? (
                            <form onSubmit={handleAddTopic} className="space-y-3">
                                <textarea
                                    rows={2}
                                    value={newName}
                                    onChange={(e) => setNewName(e.target.value)}
                                    placeholder="Enter one topic or paste multiple lines…"
                                    className="w-full resize-none border border-[#F2EFE9]/16 bg-[#060606] px-3.5 py-2 text-sm text-[#F2EFE9] outline-none placeholder:text-[#5C564F] focus:border-[#D95D24]"
                                    autoFocus
                                />
                                <div className="flex justify-end gap-2 font-mono text-xs">
                                    <button
                                        type="button"
                                        onClick={() => {
                                            setIsAdding(false);
                                            setNewName('');
                                        }}
                                        className="border border-[#F2EFE9]/14 px-3.5 py-1.5 text-[#8E867D] hover:text-[#F2EFE9]"
                                    >
                                        Cancel
                                    </button>
                                    <button
                                        type="submit"
                                        disabled={!newName.trim() || busy}
                                        className="border border-[#D95D24] bg-[#D95D24] px-4 py-1.5 font-semibold text-[#060606] hover:bg-[#E86B30] disabled:opacity-40"
                                    >
                                        Add
                                    </button>
                                </div>
                            </form>
                        ) : (
                            <button
                                type="button"
                                onClick={() => setIsAdding(true)}
                                className="w-full border border-[#F2EFE9]/12 py-2 font-mono text-xs text-[#A8A096] transition-colors hover:border-[#D95D24] hover:text-[#F2EFE9]"
                            >
                                + Add topic
                            </button>
                        )}
                    </div>
                </motion.div>
            </div>
        </div>,
        document.body
    );
};

export default RoadmapDetail;
