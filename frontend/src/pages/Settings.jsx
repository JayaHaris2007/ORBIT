import { useCallback, useEffect, useState } from 'react';
import { useAuth, useTheme } from '../context/AuthContext';
import { useAppData } from '../context/AppDataContext';
import { useNotifications } from '../hooks/useNotifications';
import { format } from 'date-fns';
import { motion, AnimatePresence } from 'framer-motion';
import ConfirmationModal from '../components/ConfirmationModal';
import {
    apiRequest,
    DEFAULT_OPENROUTER_MODEL,
    OPENROUTER_KEY_STORAGE,
    OPENROUTER_MODEL_STORAGE,
    OLLAMA_MODEL_STORAGE,
    getOpenRouterConfig,
    getOllamaModelConfig,
} from '../services/api';

const FALLBACK_OPENROUTER_FREE_MODELS = [
    { id: 'openrouter/free', name: 'OpenRouter Free Auto-Router (Recommended)', supports_tools: true },
    { id: 'meta-llama/llama-3.3-70b-instruct:free', name: 'Meta: Llama 3.3 70B Instruct (free)', supports_tools: true },
    { id: 'google/gemma-3-27b-it:free', name: 'Google: Gemma 3 27B IT (free)', supports_tools: true },
    { id: 'mistralai/mistral-small-3.1-24b-instruct:free', name: 'Mistral: Small 3.1 24B Instruct (free)', supports_tools: true },
    { id: 'qwen/qwen3-coder:free', name: 'Qwen: Qwen3 Coder (free)', supports_tools: true },
    { id: 'deepseek/deepseek-r1-0528:free', name: 'DeepSeek: R1 0528 (free)', supports_tools: false },
];

const POPULAR_OLLAMA_MODELS = [
    'qwen3.5:4b',
    'llama3.2:3b',
    'gemma3:4b',
    'deepseek-r1:8b',
    'qwen2.5-coder:7b',
    'mistral:7b',
    'phi4-mini',
];

function SettingBlock({ code, title, children }) {
    return (
        <section className="ascii-frame bg-[#0A0908]">
            <div className="border-b border-[#F2EFE9]/10 px-4 py-2.5 font-mono text-[10px] uppercase tracking-[0.16em] text-[#8E867D]">
                <span className="text-[#D95D24]">{code} //</span> {title}
            </div>
            <div className="divide-y divide-[#F2EFE9]/8">{children}</div>
        </section>
    );
}

function SettingRow({ label, hint, value, onClick, destructive = false, toggle = null }) {
    return (
        <button
            type="button"
            onClick={onClick}
            className={`flex w-full items-center justify-between gap-4 px-4 py-3.5 text-left transition-colors ${
                destructive ? 'hover:bg-[#1E0E09]' : 'hover:bg-[#12100E]'
            }`}
        >
            <div className="min-w-0">
                <div className={`text-sm font-medium ${destructive ? 'text-[#E87D42]' : 'text-[#F2EFE9]'}`}>
                    {label}
                </div>
                {hint && <div className="mt-0.5 font-mono text-[10px] text-[#7D756C]">{hint}</div>}
            </div>

            <div className="flex shrink-0 items-center gap-3 font-mono text-[11px]">
                {value && <span className="hidden text-[#8E867D] sm:inline">{value}</span>}
                {toggle !== null ? (
                    <span
                        className={`border px-2 py-0.5 text-[10px] uppercase ${
                            toggle
                                ? 'border-[#D95D24] bg-[#D95D24] font-semibold text-[#060606]'
                                : 'border-[#F2EFE9]/18 bg-[#060606] text-[#8E867D]'
                        }`}
                    >
                        {toggle ? '[on]' : '[off]'}
                    </span>
                ) : (
                    <span className={destructive ? 'text-[#D95D24]' : 'text-[#7D756C]'}>
                        {destructive ? '[exec]' : '[→]'}
                    </span>
                )}
            </div>
        </button>
    );
}

const Settings = () => {
    const { currentUser, updateDisplayName, logout } = useAuth();
    const { theme, setTheme } = useTheme();
    const { refresh } = useAppData();
    const { requestPermission } = useNotifications(currentUser);
    const [isLoading, setIsLoading] = useState(false);
    const [message, setMessage] = useState({ type: '', text: '' });

    const [modalConfig, setModalConfig] = useState({
        isOpen: false,
        title: '',
        message: '',
        type: 'danger',
        onConfirm: () => {},
        confirmString: null,
    });

    const [isProfileModalOpen, setIsProfileModalOpen] = useState(false);
    const [displayName, setDisplayName] = useState(currentUser?.displayName || '');
    const [notificationsEnabled, setNotificationsEnabled] = useState(() => {
        try {
            return (localStorage.getItem('spidey_notifications') ?? localStorage.getItem('kage_notifications')) !== 'false';
        } catch {
            return true;
        }
    });

    const [openRouterApiKey, setOpenRouterApiKey] = useState(() => getOpenRouterConfig().apiKey);
    const [openRouterModel, setOpenRouterModel] = useState(() => getOpenRouterConfig().model);
    const [showOpenRouterKey, setShowOpenRouterKey] = useState(false);
    const [hasSavedOpenRouterKey, setHasSavedOpenRouterKey] = useState(() => Boolean(getOpenRouterConfig().apiKey));
    const [openRouterFreeModels, setOpenRouterFreeModels] = useState(FALLBACK_OPENROUTER_FREE_MODELS);
    const [isRefreshingOpenRouter, setIsRefreshingOpenRouter] = useState(false);

    // Local Ollama Multi-Model Discovery, Hot-Swap & Pull State
    const [ollamaReachable, setOllamaReachable] = useState(false);
    const [ollamaModels, setOllamaModels] = useState([]);
    const [activeOllamaModel, setActiveOllamaModel] = useState(() => getOllamaModelConfig() || 'qwen3.5:4b');
    const [pullModelTag, setPullModelTag] = useState('');
    const [isRefreshingModels, setIsRefreshingModels] = useState(true);
    const [isPullingModel, setIsPullingModel] = useState(false);

    const showMessage = (type, text) => {
        setMessage({ type, text });
        setTimeout(() => setMessage({ type: '', text: '' }), 3200);
    };

    const applyOllamaModelsData = useCallback((data) => {
        setOllamaReachable(Boolean(data.reachable));
        setOllamaModels(data.models || []);
        if (data.active_model) {
            setActiveOllamaModel(data.active_model);
            try {
                localStorage.setItem(OLLAMA_MODEL_STORAGE, data.active_model);
            } catch { /* ignore */ }
        }
    }, []);

    const loadOllamaModels = useCallback(async () => {
        setIsRefreshingModels(true);
        try {
            const data = await apiRequest('/api/ollama/models');
            applyOllamaModelsData(data);
        } catch {
            setOllamaReachable(false);
        } finally {
            setIsRefreshingModels(false);
        }
    }, [applyOllamaModelsData]);

    const loadOpenRouterFreeModels = useCallback(async (forceRefresh = false) => {
        setIsRefreshingOpenRouter(true);
        try {
            const data = await apiRequest(`/api/openrouter/models${forceRefresh ? '?refresh=true' : ''}`);
            if (Array.isArray(data?.models) && data.models.length > 0) {
                setOpenRouterFreeModels(data.models);
            }
        } catch {
            // Keep curated fallback list when offline
        } finally {
            setIsRefreshingOpenRouter(false);
        }
    }, []);

    useEffect(() => {
        let cancelled = false;
        apiRequest('/api/ollama/models')
            .then((data) => {
                if (!cancelled) applyOllamaModelsData(data);
            })
            .catch(() => {
                if (!cancelled) setOllamaReachable(false);
            })
            .finally(() => {
                if (!cancelled) setIsRefreshingModels(false);
            });
        apiRequest('/api/openrouter/models')
            .then((data) => {
                if (!cancelled && Array.isArray(data?.models) && data.models.length > 0) {
                    setOpenRouterFreeModels(data.models);
                }
            })
            .catch(() => {});
        return () => {
            cancelled = true;
        };
    }, [applyOllamaModelsData]);

    const handleSelectOllamaModel = async (nextModel) => {
        const chosen = String(nextModel || '').trim();
        if (!chosen) return;
        setActiveOllamaModel(chosen);
        try {
            const res = await apiRequest('/api/ollama/select', {
                method: 'POST',
                body: JSON.stringify({ model: chosen, persist: true }),
            });
            const resolved = res.active_model || chosen;
            setActiveOllamaModel(resolved);
            if (Array.isArray(res.models)) setOllamaModels(res.models);
            try {
                localStorage.setItem(OLLAMA_MODEL_STORAGE, resolved);
            } catch { /* ignore */ }
            window.dispatchEvent(new CustomEvent('orbit:ollama_model_changed', { detail: { model: resolved } }));
            showMessage('success', `Active Ollama model: ${resolved}`);
        } catch (err) {
            showMessage('error', err.message || 'Could not switch Ollama model.');
        }
    };

    const handlePullOllamaModel = async (e) => {
        e?.preventDefault?.();
        const tag = pullModelTag.trim();
        if (!tag || isPullingModel) return;
        setIsPullingModel(true);
        showMessage('success', `Pulling ${tag} from Ollama…`);
        try {
            const res = await apiRequest('/api/ollama/pull', {
                method: 'POST',
                body: JSON.stringify({ model: tag, select_after: true }),
            });
            const resolved = res.active_model || tag;
            setActiveOllamaModel(resolved);
            setPullModelTag('');
            if (Array.isArray(res.models)) setOllamaModels(res.models);
            try {
                localStorage.setItem(OLLAMA_MODEL_STORAGE, resolved);
            } catch { /* ignore */ }
            window.dispatchEvent(new CustomEvent('orbit:ollama_model_changed', { detail: { model: resolved } }));
            showMessage('success', `Pulled & activated ${resolved}.`);
        } catch (err) {
            showMessage('error', err.message || `Failed to pull ${tag}.`);
        } finally {
            setIsPullingModel(false);
        }
    };

    const handleUpdateProfile = async (e) => {
        e.preventDefault();
        setIsLoading(true);
        try {
            updateDisplayName?.(displayName);
            showMessage('success', 'Profile updated.');
            setIsProfileModalOpen(false);
        } catch (error) {
            console.error(error);
            showMessage('error', 'Failed to update profile.');
        } finally {
            setIsLoading(false);
        }
    };

    const handleResetPassword = () => {
        setModalConfig({
            isOpen: true,
            title: 'Local Authentication',
            message: 'Password management is handled locally by this ORBIT runtime.',
            type: 'default',
            confirmString: null,
            onConfirm: async () => {
                showMessage('success', 'Local authentication verified.');
            },
        });
    };

    const handleToggleNotifications = async () => {
        const newState = !notificationsEnabled;
        if (newState) {
            const perm = await requestPermission();
            if (perm !== 'granted') {
                showMessage('error', 'Notification permission denied.');
                return;
            }
        }
        setNotificationsEnabled(newState);
        try {
            localStorage.setItem('spidey_notifications', String(newState));
        } catch (error) {
            console.error(error);
            setNotificationsEnabled(!newState);
            showMessage('error', 'Failed to save preference.');
        }
    };

    const handleThemeChange = (event) => {
        setTheme(event.target.value);
        showMessage('success', 'Theme updated.');
    };

    const handleSaveOpenRouterConfig = (e) => {
        e.preventDefault();
        const trimmedKey = openRouterApiKey.trim();
        const chosenModel = (openRouterModel || DEFAULT_OPENROUTER_MODEL).trim();
        try {
            if (trimmedKey) {
                localStorage.setItem(OPENROUTER_KEY_STORAGE, trimmedKey);
                localStorage.setItem(OPENROUTER_MODEL_STORAGE, chosenModel);
                setHasSavedOpenRouterKey(true);
                showMessage('success', `OpenRouter free model active (${chosenModel}).`);
            } else {
                localStorage.removeItem(OPENROUTER_KEY_STORAGE);
                localStorage.setItem(OPENROUTER_MODEL_STORAGE, chosenModel);
                setHasSavedOpenRouterKey(false);
                showMessage('success', 'Cleared OpenRouter key — using local Ollama.');
            }
            window.dispatchEvent(new CustomEvent('orbit:openrouter_config_changed'));
        } catch (error) {
            console.error(error);
            showMessage('error', 'Failed to save OpenRouter API key.');
        }
    };

    const handleClearOpenRouterConfig = () => {
        try {
            localStorage.removeItem(OPENROUTER_KEY_STORAGE);
            setOpenRouterApiKey('');
            setHasSavedOpenRouterKey(false);
            window.dispatchEvent(new CustomEvent('orbit:openrouter_config_changed'));
            showMessage('success', 'Switched back to local Ollama.');
        } catch (error) {
            console.error(error);
            showMessage('error', 'Failed to clear OpenRouter API key.');
        }
    };

    const wipeDatabaseAndSyncUi = async () => {
        try {
            await apiRequest('/api/database', { method: 'DELETE' });
        } catch (err) {
            if (String(err?.message || '').toLowerCase().includes('not found')) {
                const [tasksData, habitsData, memData, remData, rmData] = await Promise.all([
                    apiRequest('/api/tasks?include_completed=true').catch(() => ({ tasks: [] })),
                    apiRequest('/api/habits').catch(() => ({ habits: [] })),
                    apiRequest('/api/memories').catch(() => ({ memories: [] })),
                    apiRequest('/api/reminders').catch(() => ({ reminders: [] })),
                    apiRequest('/api/learning/roadmaps').catch(() => ({ roadmaps: [] })),
                ]);
                await Promise.all([
                    apiRequest('/api/chats', { method: 'DELETE' }).catch(() => {}),
                    ...(tasksData.tasks || []).map((t) => apiRequest(`/api/tasks/${t.id}`, { method: 'DELETE' }).catch(() => {})),
                    ...(habitsData.habits || []).map((h) => apiRequest(`/api/habits/${h.id}`, { method: 'DELETE' }).catch(() => {})),
                    ...(memData.memories || []).map((m) => apiRequest(`/api/memories/${m.id}`, { method: 'DELETE' }).catch(() => {})),
                    ...(remData.reminders || []).map((r) => apiRequest(`/api/reminders/${r.id}`, { method: 'DELETE' }).catch(() => {})),
                    ...(rmData.roadmaps || []).map((rm) => apiRequest(`/api/learning/roadmaps/${rm.id}`, { method: 'DELETE' }).catch(() => {})),
                ]);
            } else {
                throw err;
            }
        }
        try {
            localStorage.removeItem('spidey_active_chat_id');
            localStorage.removeItem('jarvis_active_chat_id');
        } catch { /* ignore */ }
        refresh?.();
        window.dispatchEvent(new CustomEvent('orbit:data_reset'));
        window.dispatchEvent(
            new CustomEvent('orbit:refresh', {
                detail: { sections: ['tasks', 'habits', 'memories', 'reminders', 'learning', 'gamification'] },
            })
        );
    };

    const handleDeleteAllDatabaseData = () => {
        setModalConfig({
            isOpen: true,
            title: 'Delete All Database Data',
            message: 'This will permanently erase all tasks, daily habits, reminders, memories, chat history, learning roadmaps, and XP from assistant.db.',
            type: 'danger',
            confirmString: 'DELETE',
            onConfirm: async () => {
                setIsLoading(true);
                try {
                    await wipeDatabaseAndSyncUi();
                    showMessage('success', 'All database data permanently erased.');
                } catch (error) {
                    console.error(error);
                    showMessage('error', error.message || 'Failed to delete database data.');
                } finally {
                    setIsLoading(false);
                }
            },
        });
    };

    const handleDeleteAccount = () => {
        setModalConfig({
            isOpen: true,
            title: 'Delete Account & All Data',
            message: 'Are you sure you want to wipe all local data and reset your session?',
            type: 'danger',
            confirmString: 'DELETE',
            onConfirm: async () => {
                setIsLoading(true);
                try {
                    await wipeDatabaseAndSyncUi();
                    showMessage('success', 'All database data erased.');
                    logout();
                } catch (error) {
                    console.error(error);
                    showMessage('error', 'Failed to delete account data.');
                    setIsLoading(false);
                }
            },
        });
    };

    return (
        <div className="relative mx-auto max-w-3xl space-y-6 pb-12">
            <header className="border-b border-[#F2EFE9]/14 pb-4">
                <span className="font-mono text-[10px] uppercase tracking-[0.2em] text-[#D95D24]">
                    06 // system_configuration
                </span>
                <h1 className="mt-1 text-2xl font-semibold tracking-tight text-[#F2EFE9]">Settings</h1>
            </header>

            <AnimatePresence>
                {message.text && (
                    <motion.div
                        initial={{ opacity: 0, y: -12 }}
                        animate={{ opacity: 1, y: 0 }}
                        exit={{ opacity: 0, y: -12 }}
                        className={`fixed right-5 top-14 z-50 border px-4 py-2.5 font-mono text-xs ${
                            message.type === 'error'
                                ? 'border-[#D95D24] bg-[#210E08] text-[#F2EFE9]'
                                : 'border-[#D95D24] bg-[#0B0A09] text-[#F2EFE9]'
                        }`}
                    >
                        // {message.text}
                    </motion.div>
                )}
            </AnimatePresence>

            {/* Profile Card */}
            <div className="ascii-frame flex items-center gap-4 bg-[#0A0908] p-5">
                <div className="grid h-12 w-12 shrink-0 place-items-center border border-[#D95D24] bg-[#190F09] font-mono text-lg font-bold text-[#E87D42]">
                    {currentUser?.displayName?.charAt(0)?.toUpperCase() || 'S'}
                </div>
                <div className="min-w-0 flex-1">
                    <h2 className="truncate text-lg font-semibold text-[#F2EFE9]">
                        {currentUser?.displayName || 'Shadow Hunter'}
                    </h2>
                    <p className="font-mono text-[11px] text-[#8E867D]">
                        local-runtime · joined{' '}
                        {currentUser?.metadata?.creationTime
                            ? format(new Date(currentUser.metadata.creationTime), 'MMM yyyy')
                            : 'active'}
                    </p>
                </div>
                <button
                    type="button"
                    onClick={() => setIsProfileModalOpen(true)}
                    className="border border-[#F2EFE9]/16 bg-[#060606] px-3 py-1.5 font-mono text-[10px] uppercase text-[#F2EFE9] hover:border-[#D95D24] hover:text-[#D95D24]"
                >
                    [edit]
                </button>
            </div>

            <SettingBlock code="01" title="Appearance & Notifications">
                <div className="flex items-center justify-between gap-4 px-4 py-3.5">
                    <div>
                        <div className="text-sm font-medium text-[#F2EFE9]">Theme Palette</div>
                        <div className="mt-0.5 font-mono text-[10px] text-[#7D756C]">
                            Workspace surface tone
                        </div>
                    </div>
                    <select
                        value={theme}
                        onChange={handleThemeChange}
                        className="border border-[#F2EFE9]/18 bg-[#060606] px-3 py-1.5 font-mono text-xs text-[#F2EFE9] outline-none focus:border-[#D95D24]"
                    >
                        <option value="dark">Obsidian (Default)</option>
                        <option value="midnight">Midnight</option>
                        <option value="light">Paper Light</option>
                    </select>
                </div>
                <SettingRow
                    label="Desktop Notifications"
                    hint="Alert on scheduled reminders and proactive check-ins"
                    toggle={notificationsEnabled}
                    onClick={handleToggleNotifications}
                />
                <SettingRow
                    label="Local Authentication"
                    hint="Verify local session credentials"
                    onClick={handleResetPassword}
                />
            </SettingBlock>

            {/* Local Ollama Universal Model Selector + Pull */}
            <section className="ascii-frame bg-[#0A0908]">
                <div className="flex items-center justify-between border-b border-[#F2EFE9]/10 px-4 py-2.5 font-mono text-[10px] uppercase tracking-[0.16em]">
                    <span className="text-[#8E867D]">
                        <span className="text-[#D95D24]">02 //</span> Local Ollama Models (Supports All Models)
                    </span>
                    <span className={ollamaReachable ? 'text-[#D95D24]' : 'text-[#6E675F]'}>
                        {ollamaReachable ? `● ollama:${activeOllamaModel}` : '○ ollama offline'}
                    </span>
                </div>

                <div className="space-y-4 p-4">
                    <p className="font-mono text-[11px] leading-relaxed text-[#8E867D]">
                        Switch between any locally installed Ollama model instantly (Qwen, Llama, Gemma, DeepSeek-R1, Mistral, Phi, CodeLlama, custom GGUFs). Models without native tool-calling automatically adapt to context-injected streaming mode.
                    </p>

                    <div>
                        <div className="mb-1.5 flex items-center justify-between font-mono text-[10px] uppercase tracking-[0.14em] text-[#8E867D]">
                            <label htmlFor="ollama-model-select">Active Installed Model</label>
                            <button
                                type="button"
                                onClick={loadOllamaModels}
                                disabled={isRefreshingModels}
                                className="text-[#CFC9BF] transition-colors hover:text-[#D95D24] disabled:opacity-40"
                            >
                                {isRefreshingModels ? '[scanning…]' : '[↻ refresh]'}
                            </button>
                        </div>

                        <select
                            id="ollama-model-select"
                            value={activeOllamaModel}
                            onChange={(e) => handleSelectOllamaModel(e.target.value)}
                            className="w-full border border-[#F2EFE9]/16 bg-[#060606] px-3 py-2 font-mono text-xs text-[#F2EFE9] outline-none focus:border-[#D95D24]"
                        >
                            {!ollamaModels.some((m) => m.name === activeOllamaModel) && (
                                <option value={activeOllamaModel}>{activeOllamaModel} (configured)</option>
                            )}
                            {ollamaModels
                                .filter((m) => !m.is_embedding)
                                .map((m) => {
                                    const metaParts = [m.name];
                                    if (m.parameter_size) metaParts.push(m.parameter_size);
                                    if (m.quantization_level) metaParts.push(m.quantization_level);
                                    if (m.loaded) metaParts.push('[LOADED]');
                                    return (
                                        <option key={m.name} value={m.name}>
                                            {metaParts.join(' · ')}
                                        </option>
                                    );
                                })}
                        </select>
                    </div>

                    <form onSubmit={handlePullOllamaModel} className="space-y-2.5 border-t border-[#F2EFE9]/10 pt-3.5">
                        <label className="block font-mono text-[10px] uppercase tracking-[0.14em] text-[#8E867D]">
                            Pull or Switch to Any Ollama Library Tag
                        </label>
                        <div className="flex gap-2">
                            <input
                                type="text"
                                value={pullModelTag}
                                onChange={(e) => setPullModelTag(e.target.value)}
                                placeholder="e.g. llama3.2:3b, gemma3:4b, deepseek-r1:8b, mistral"
                                className="min-w-0 flex-1 border border-[#F2EFE9]/16 bg-[#060606] px-3 py-2 font-mono text-xs text-[#F2EFE9] outline-none placeholder:text-[#5C564F] focus:border-[#D95D24]"
                            />
                            <button
                                type="submit"
                                disabled={!pullModelTag.trim() || isPullingModel}
                                className="shrink-0 border border-[#D95D24] bg-[#D95D24] px-3.5 py-2 font-mono text-[11px] font-semibold uppercase text-[#060606] transition-colors hover:bg-[#E86B30] disabled:opacity-40"
                            >
                                {isPullingModel ? '[pulling…]' : '[pull & use]'}
                            </button>
                        </div>

                        <div className="flex flex-wrap gap-1.5 pt-0.5 font-mono text-[10px]">
                            {POPULAR_OLLAMA_MODELS.map((preset) => (
                                <button
                                    key={preset}
                                    type="button"
                                    onClick={() => setPullModelTag(preset)}
                                    className="border border-[#F2EFE9]/12 bg-[#060606] px-2 py-0.5 text-[#8E867D] transition-colors hover:border-[#D95D24] hover:text-[#F2EFE9]"
                                >
                                    {preset}
                                </button>
                            ))}
                        </div>
                    </form>
                </div>
            </section>

            {/* OpenRouter Free Models API */}
            <section className="ascii-frame bg-[#0A0908]">
                <div className="flex items-center justify-between border-b border-[#F2EFE9]/10 px-4 py-2.5 font-mono text-[10px] uppercase tracking-[0.16em]">
                    <span className="text-[#8E867D]">
                        <span className="text-[#D95D24]">03 //</span> OpenRouter Free Models (API)
                    </span>
                    <span className={hasSavedOpenRouterKey ? 'text-[#D95D24]' : 'text-[#8E867D]'}>
                        {hasSavedOpenRouterKey ? `openrouter:${openRouterModel}` : `ollama:${activeOllamaModel}`}
                    </span>
                </div>

                <form onSubmit={handleSaveOpenRouterConfig} className="space-y-4 p-4">
                    <p className="font-mono text-[11px] leading-relaxed text-[#8E867D]">
                        Optionally provide an OpenRouter API key (stored only in this browser) to run ORBIT with zero-cost{' '}
                        <code className="text-[#F2EFE9]">:free</code> models via{' '}
                        <a
                            href="https://openrouter.ai/keys"
                            target="_blank"
                            rel="noreferrer"
                            className="text-[#D95D24] underline underline-offset-2 hover:text-[#E87D42]"
                        >
                            openrouter.ai/keys
                        </a>
                        .
                    </p>

                    <div>
                        <label className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.14em] text-[#8E867D]">
                            OpenRouter API Key
                        </label>
                        <div className="flex gap-2">
                            <input
                                type={showOpenRouterKey ? 'text' : 'password'}
                                value={openRouterApiKey}
                                onChange={(e) => setOpenRouterApiKey(e.target.value)}
                                placeholder="sk-or-v1-..."
                                autoComplete="off"
                                className="min-w-0 flex-1 border border-[#F2EFE9]/16 bg-[#060606] px-3 py-2 font-mono text-xs text-[#F2EFE9] outline-none focus:border-[#D95D24]"
                            />
                            <button
                                type="button"
                                onClick={() => setShowOpenRouterKey((v) => !v)}
                                className="border border-[#F2EFE9]/16 bg-[#060606] px-3 py-2 font-mono text-[10px] uppercase text-[#8E867D] hover:border-[#D95D24] hover:text-[#F2EFE9]"
                            >
                                {showOpenRouterKey ? '[hide]' : '[show]'}
                            </button>
                        </div>
                    </div>

                    <div>
                        <div className="mb-1.5 flex items-center justify-between">
                            <label className="font-mono text-[10px] uppercase tracking-[0.14em] text-[#8E867D]">
                                Free Model ({openRouterFreeModels.length} available)
                            </label>
                            <button
                                type="button"
                                onClick={() => loadOpenRouterFreeModels(true)}
                                disabled={isRefreshingOpenRouter}
                                className="font-mono text-[10px] uppercase text-[#8E867D] hover:text-[#D95D24] disabled:opacity-40"
                            >
                                {isRefreshingOpenRouter ? '[refreshing…]' : '[refresh_list]'}
                            </button>
                        </div>
                        <select
                            value={
                                openRouterFreeModels.some((m) => m.id === openRouterModel)
                                    ? openRouterModel
                                    : '__custom__'
                            }
                            onChange={(e) => {
                                if (e.target.value !== '__custom__') {
                                    setOpenRouterModel(e.target.value);
                                }
                            }}
                            className="w-full border border-[#F2EFE9]/16 bg-[#060606] px-3 py-2 font-mono text-xs text-[#F2EFE9] outline-none focus:border-[#D95D24]"
                        >
                            {openRouterFreeModels.map((m) => (
                                <option key={m.id} value={m.id}>
                                    {m.id}
                                    {m.supports_tools ? ' · tools' : ''}
                                    {m.context_length ? ` · ${Math.round(m.context_length / 1000)}k ctx` : ''}
                                </option>
                            ))}
                            {!openRouterFreeModels.some((m) => m.id === openRouterModel) && (
                                <option value="__custom__">{openRouterModel} (custom)</option>
                            )}
                        </select>
                        <input
                            type="text"
                            value={openRouterModel}
                            onChange={(e) => setOpenRouterModel(e.target.value)}
                            placeholder="openrouter/free or any :free model slug"
                            className="mt-2 w-full border border-[#F2EFE9]/12 bg-[#060606] px-3 py-1.5 font-mono text-[11px] text-[#A8A096] outline-none focus:border-[#D95D24] focus:text-[#F2EFE9]"
                        />
                    </div>

                    <div className="flex items-center gap-2.5 pt-1 font-mono text-xs uppercase">
                        <button
                            type="submit"
                            className="flex-1 border border-[#D95D24] bg-[#D95D24] py-2.5 font-semibold text-[#060606] hover:bg-[#E86B30]"
                        >
                            [save_config]
                        </button>
                        {hasSavedOpenRouterKey && (
                            <button
                                type="button"
                                onClick={handleClearOpenRouterConfig}
                                className="border border-[#D95D24]/50 bg-[#1B0E09] px-4 py-2.5 text-[#E87D42] hover:bg-[#D95D24] hover:text-[#060606]"
                            >
                                [use_ollama]
                            </button>
                        )}
                    </div>
                </form>
            </section>

            {/* Danger Zone */}
            <SettingBlock code="04" title="Danger Zone">
                <SettingRow
                    label="Delete All Database Data"
                    hint="Wipe tasks, habits, chats, reminders, memories, and roadmaps"
                    onClick={handleDeleteAllDatabaseData}
                    destructive
                />
                <SettingRow
                    label="Reset Local Account & Data"
                    hint="Erase database and reset active session"
                    onClick={handleDeleteAccount}
                    destructive
                />
            </SettingBlock>

            <div className="pt-2 text-center font-mono text-[10px] uppercase tracking-[0.2em] text-[#5C564F]">
                ORBIT // Neural OS v2.0
            </div>

            {/* Edit Profile Modal */}
            <AnimatePresence>
                {isProfileModalOpen && (
                    <div role="dialog" aria-modal="true" className="fixed inset-0 z-50 flex items-center justify-center bg-black/85 p-4">
                        <motion.div
                            initial={{ opacity: 0, y: 8 }}
                            animate={{ opacity: 1, y: 0 }}
                            exit={{ opacity: 0, y: 4 }}
                            className="ascii-frame relative w-full max-w-sm bg-[#0A0908] p-6"
                        >
                            <div className="mb-4 flex items-center justify-between border-b border-[#F2EFE9]/12 pb-3 font-mono text-[10px] uppercase tracking-[0.16em]">
                                <span className="text-[#D95D24]">// update_profile</span>
                                <button
                                    type="button"
                                    onClick={() => setIsProfileModalOpen(false)}
                                    className="text-[#8E867D] hover:text-[#F2EFE9]"
                                >
                                    [x]
                                </button>
                            </div>
                            <form onSubmit={handleUpdateProfile} className="space-y-4">
                                <div>
                                    <label className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.14em] text-[#8E867D]">
                                        Display Name
                                    </label>
                                    <input
                                        type="text"
                                        value={displayName}
                                        onChange={(e) => setDisplayName(e.target.value)}
                                        className="w-full border border-[#F2EFE9]/16 bg-[#060606] px-3 py-2 font-mono text-sm text-[#F2EFE9] outline-none focus:border-[#D95D24]"
                                        autoFocus
                                    />
                                </div>
                                <button
                                    type="submit"
                                    disabled={isLoading || !displayName.trim()}
                                    className="w-full border border-[#D95D24] bg-[#D95D24] py-2.5 font-mono text-xs font-semibold uppercase text-[#060606] hover:bg-[#E86B30] disabled:opacity-40"
                                >
                                    {isLoading ? '[saving...]' : '[save_profile]'}
                                </button>
                            </form>
                        </motion.div>
                    </div>
                )}
            </AnimatePresence>

            <ConfirmationModal
                isOpen={modalConfig.isOpen}
                onClose={() => setModalConfig((prev) => ({ ...prev, isOpen: false }))}
                onConfirm={modalConfig.onConfirm}
                title={modalConfig.title}
                message={modalConfig.message}
                type={modalConfig.type}
                confirmString={modalConfig.confirmString}
            />
        </div>
    );
};

export default Settings;
