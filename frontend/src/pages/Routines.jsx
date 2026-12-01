import { useCallback, useEffect, useState } from 'react';
import { CalendarClock, Check, Clock, Plus, Trash2 } from 'lucide-react';
import { routineService } from '../services/routineService';
import { useAppData } from '../context/AppDataContext';

const WEEKDAYS = [
    { key: 'mon', label: 'Mon' },
    { key: 'tue', label: 'Tue' },
    { key: 'wed', label: 'Wed' },
    { key: 'thu', label: 'Thu' },
    { key: 'fri', label: 'Fri' },
    { key: 'sat', label: 'Sat' },
    { key: 'sun', label: 'Sun' },
];

const EMPTY_STEP = {
    title: '',
    time_of_day: '08:00',
    schedule_type: 'daily',
    days_of_week: ['mon', 'wed', 'fri'],
    interval_days: 2,
    notes: '',
    duration_days: '',
};

export default function Routines() {
    const { revision, refresh } = useAppData();
    const [routines, setRoutines] = useState([]);
    const [todaySteps, setTodaySteps] = useState([]);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');

    // New routine form
    const [creatingRoutine, setCreatingRoutine] = useState(false);
    const [routineName, setRoutineName] = useState('');
    const [routineDesc, setRoutineDesc] = useState('');

    // Inline step form (keyed by routineId)
    const [addingForRoutineId, setAddingForRoutineId] = useState(null);
    const [stepForm, setStepForm] = useState(EMPTY_STEP);

    const loadRoutines = useCallback(async () => {
        try {
            const data = await routineService.listRoutines();
            setRoutines(data.routines || []);
            setTodaySteps(data.today_steps || []);
            setError('');
        } catch (err) {
            setError(err.message || 'Could not load routines.');
        } finally {
            setLoading(false);
        }
    }, []);

    useEffect(() => {
        let cancelled = false;
        (async () => {
            try {
                const data = await routineService.listRoutines();
                if (cancelled) return;
                setRoutines(data.routines || []);
                setTodaySteps(data.today_steps || []);
                setError('');
            } catch (err) {
                if (cancelled) return;
                setError(err.message || 'Could not load routines.');
            } finally {
                if (!cancelled) setLoading(false);
            }
        })();
        return () => {
            cancelled = true;
        };
    }, [revision]);

    const handleCreateRoutine = async (e) => {
        e.preventDefault();
        const name = routineName.trim();
        if (!name) return;
        try {
            const res = await routineService.createRoutine({
                name,
                description: routineDesc.trim(),
            });
            setRoutineName('');
            setRoutineDesc('');
            setCreatingRoutine(false);
            if (res.routine?.id) {
                setAddingForRoutineId(res.routine.id);
                setStepForm(EMPTY_STEP);
            }
            await loadRoutines();
            refresh();
        } catch (err) {
            setError(err.message || 'Could not create routine.');
        }
    };

    const handleDeleteRoutine = async (routineId) => {
        try {
            await routineService.deleteRoutine(routineId);
            if (addingForRoutineId === routineId) setAddingForRoutineId(null);
            await loadRoutines();
            refresh();
        } catch (err) {
            setError(err.message || 'Could not delete routine.');
        }
    };

    const handleAddStep = async (e, routineId) => {
        e.preventDefault();
        const title = stepForm.title.trim();
        if (!title) return;
        try {
            const payload = {
                title,
                time_of_day: stepForm.time_of_day || '09:00',
                schedule_type: stepForm.schedule_type,
                notes: stepForm.notes.trim(),
            };
            if (stepForm.schedule_type === 'weekdays') {
                payload.days_of_week = stepForm.days_of_week.length ? stepForm.days_of_week : ['mon', 'wed', 'fri'];
            } else if (stepForm.schedule_type === 'interval') {
                payload.interval_days = Math.max(2, Number(stepForm.interval_days) || 2);
            }
            if (stepForm.duration_days && Number(stepForm.duration_days) > 0) {
                payload.duration_days = Number(stepForm.duration_days);
            }
            await routineService.addStep(routineId, payload);
            setStepForm(EMPTY_STEP);
            setAddingForRoutineId(null);
            await loadRoutines();
            refresh();
        } catch (err) {
            setError(err.message || 'Could not add step.');
        }
    };

    const handleToggleStep = async (step) => {
        try {
            await routineService.toggleStep(step.id, !step.completed_today);
            await loadRoutines();
            refresh();
        } catch (err) {
            setError(err.message || 'Could not update step.');
        }
    };

    const handleDeleteStep = async (stepId) => {
        try {
            await routineService.deleteStep(stepId);
            await loadRoutines();
            refresh();
        } catch (err) {
            setError(err.message || 'Could not delete step.');
        }
    };

    const toggleWeekday = (dayKey) => {
        setStepForm((prev) => {
            const exists = prev.days_of_week.includes(dayKey);
            const next = exists
                ? prev.days_of_week.filter((d) => d !== dayKey)
                : [...prev.days_of_week, dayKey];
            return { ...prev, days_of_week: next };
        });
    };

    const doneToday = todaySteps.filter((s) => s.completed_today).length;

    return (
        <div data-spidey-section="routines" className="space-y-6">
            {error && (
                <div className="border border-[#D95D24]/60 bg-[#1A0D07] px-4 py-2.5 font-mono text-xs text-[#FFB380]">
                    {error}
                </div>
            )}

            {/* TODAY'S SCHEDULE */}
            <section className="border border-[#F2EFE9]/12 bg-[#0C0B0A] p-5">
                <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#F2EFE9]/10 pb-3">
                    <div>
                        <p className="font-mono text-[10px] uppercase tracking-[0.2em] text-[#D95D24]">
                            Today&apos;s Regimen
                        </p>
                        <h3 className="mt-0.5 text-sm font-medium text-[#F2EFE9]">
                            Scheduled Steps for Today
                        </h3>
                    </div>
                    <span className="border border-[#F2EFE9]/14 bg-[#141210] px-2.5 py-1 font-mono text-[11px] text-[#CFC9BF]">
                        {doneToday} / {todaySteps.length} DONE
                    </span>
                </div>

                {loading ? (
                    <p className="py-6 text-center font-mono text-xs text-[#7D756C]">Loading schedule…</p>
                ) : todaySteps.length === 0 ? (
                    <p className="py-5 text-xs text-[#8E867D]">
                        No routine steps due today. Create a routine below or tell ORBIT your schedule in chat
                        (e.g., &ldquo;Add Hair Care routine: shampoo Mon/Wed/Fri at 8 AM, tablet daily at 9 AM, lotion nightly at 10 PM&rdquo;).
                    </p>
                ) : (
                    <div className="mt-3.5 space-y-2">
                        {todaySteps.map((step) => (
                            <div
                                key={step.id}
                                className={`flex items-center justify-between gap-3 border px-3.5 py-2.5 transition-colors ${
                                    step.completed_today
                                        ? 'border-[#22C55E]/35 bg-[#0C1510]/70'
                                        : 'border-[#F2EFE9]/12 bg-[#11100E] hover:border-[#D95D24]/50'
                                }`}
                            >
                                <button
                                    type="button"
                                    onClick={() => handleToggleStep(step)}
                                    className="flex min-w-0 flex-1 items-center gap-3 text-left"
                                >
                                    <span
                                        className={`flex h-5 w-5 shrink-0 items-center justify-center border transition-colors ${
                                            step.completed_today
                                                ? 'border-[#22C55E] bg-[#22C55E] text-[#060606]'
                                                : 'border-[#F2EFE9]/30 bg-transparent text-transparent'
                                        }`}
                                    >
                                        <Check size={13} strokeWidth={2.6} />
                                    </span>
                                    <div className="min-w-0 flex-1">
                                        <div className="flex flex-wrap items-center gap-2">
                                            <span
                                                className={`text-sm font-medium ${
                                                    step.completed_today ? 'text-[#8E867D] line-through' : 'text-[#F2EFE9]'
                                                }`}
                                            >
                                                {step.title}
                                            </span>
                                            <span className="border border-[#F2EFE9]/12 px-1.5 py-0.5 font-mono text-[10px] text-[#A8A096]">
                                                {step.routine_name}
                                            </span>
                                        </div>
                                        {step.notes && (
                                            <p className="mt-0.5 truncate text-xs text-[#8E867D]">{step.notes}</p>
                                        )}
                                    </div>
                                </button>

                                <div className="flex shrink-0 items-center gap-2 font-mono text-[11px] text-[#FF944D]">
                                    <Clock size={12} />
                                    <span>{step.time_label}</span>
                                </div>
                            </div>
                        ))}
                    </div>
                )}
            </section>

            {/* ROUTINE GROUPS HEADER */}
            <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                    <h3 className="text-sm font-medium text-[#F2EFE9]">Your Routines</h3>
                    <p className="text-xs text-[#7D756C]">
                        Group medications, hair care, skincare, or weekly schedules with automatic alerts.
                    </p>
                </div>
                <button
                    type="button"
                    onClick={() => setCreatingRoutine((v) => !v)}
                    className="flex items-center gap-1.5 border border-[#D95D24] bg-[#D95D24]/15 px-3 py-1.5 font-mono text-xs text-[#F2EFE9] transition-colors hover:bg-[#D95D24] hover:text-[#060606]"
                >
                    <Plus size={14} />
                    <span>New Routine</span>
                </button>
            </div>

            {creatingRoutine && (
                <form
                    onSubmit={handleCreateRoutine}
                    className="space-y-3 border border-[#D95D24]/45 bg-[#120D0A] p-4"
                >
                    <div className="grid gap-3 sm:grid-cols-2">
                        <div>
                            <label className="block font-mono text-[10px] uppercase tracking-wider text-[#A8A096]">
                                Routine Name
                            </label>
                            <input
                                type="text"
                                value={routineName}
                                onChange={(e) => setRoutineName(e.target.value)}
                                placeholder="e.g. Hair Care Routine"
                                required
                                className="mt-1 w-full border border-[#F2EFE9]/15 bg-[#090807] px-3 py-2 text-xs text-[#F2EFE9] outline-none focus:border-[#D95D24]"
                            />
                        </div>
                        <div>
                            <label className="block font-mono text-[10px] uppercase tracking-wider text-[#A8A096]">
                                Description (optional)
                            </label>
                            <input
                                type="text"
                                value={routineDesc}
                                onChange={(e) => setRoutineDesc(e.target.value)}
                                placeholder="e.g. Dermatologist anti-dandruff & hair fall plan"
                                className="mt-1 w-full border border-[#F2EFE9]/15 bg-[#090807] px-3 py-2 text-xs text-[#F2EFE9] outline-none focus:border-[#D95D24]"
                            />
                        </div>
                    </div>
                    <div className="flex justify-end gap-2 font-mono text-xs">
                        <button
                            type="button"
                            onClick={() => setCreatingRoutine(false)}
                            className="border border-[#F2EFE9]/15 px-3 py-1.5 text-[#8E867D] hover:text-[#F2EFE9]"
                        >
                            Cancel
                        </button>
                        <button
                            type="submit"
                            className="border border-[#D95D24] bg-[#D95D24] px-3.5 py-1.5 font-semibold text-[#060606] hover:bg-[#E86B30]"
                        >
                            Create Routine
                        </button>
                    </div>
                </form>
            )}

            {/* ROUTINE CARDS */}
            <div className="space-y-4">
                {routines.map((routine) => {
                    const isAdding = addingForRoutineId === routine.id;
                    return (
                        <div
                            key={routine.id}
                            className="border border-[#F2EFE9]/12 bg-[#0B0A09] p-4"
                        >
                            <div className="flex items-start justify-between gap-3 border-b border-[#F2EFE9]/10 pb-3">
                                <div className="min-w-0">
                                    <div className="flex items-center gap-2">
                                        <CalendarClock size={15} className="shrink-0 text-[#D95D24]" />
                                        <h4 className="truncate text-sm font-medium text-[#F2EFE9]">
                                            {routine.name}
                                        </h4>
                                    </div>
                                    {routine.description && (
                                        <p className="mt-1 text-xs text-[#8E867D]">{routine.description}</p>
                                    )}
                                </div>

                                <div className="flex shrink-0 items-center gap-2">
                                    <button
                                        type="button"
                                        onClick={() => {
                                            if (isAdding) {
                                                setAddingForRoutineId(null);
                                            } else {
                                                setAddingForRoutineId(routine.id);
                                                setStepForm(EMPTY_STEP);
                                            }
                                        }}
                                        className="flex items-center gap-1 border border-[#F2EFE9]/16 px-2.5 py-1 font-mono text-[11px] text-[#CFC9BF] hover:border-[#D95D24] hover:text-[#F2EFE9]"
                                    >
                                        <Plus size={12} />
                                        <span>Add Step</span>
                                    </button>
                                    <button
                                        type="button"
                                        onClick={() => handleDeleteRoutine(routine.id)}
                                        title="Delete routine"
                                        className="border border-[#F2EFE9]/12 p-1.5 text-[#7D756C] hover:border-[#EF4444]/60 hover:text-[#EF4444]"
                                    >
                                        <Trash2 size={13} />
                                    </button>
                                </div>
                            </div>

                            {isAdding && (
                                <form
                                    onSubmit={(e) => handleAddStep(e, routine.id)}
                                    className="mt-3 space-y-3 border border-[#D95D24]/35 bg-[#120D0A] p-3.5"
                                >
                                    <div className="grid gap-3 sm:grid-cols-3">
                                        <div className="sm:col-span-2">
                                            <label className="block font-mono text-[10px] uppercase text-[#A8A096]">
                                                Step Title
                                            </label>
                                            <input
                                                type="text"
                                                value={stepForm.title}
                                                onChange={(e) => setStepForm((p) => ({ ...p, title: e.target.value }))}
                                                placeholder="e.g. Anti-dandruff Shampoo, Hair Tablet, Scalp Lotion"
                                                required
                                                className="mt-1 w-full border border-[#F2EFE9]/15 bg-[#090807] px-2.5 py-1.5 text-xs text-[#F2EFE9] outline-none focus:border-[#D95D24]"
                                            />
                                        </div>
                                        <div>
                                            <label className="block font-mono text-[10px] uppercase text-[#A8A096]">
                                                Time
                                            </label>
                                            <input
                                                type="time"
                                                value={stepForm.time_of_day}
                                                onChange={(e) => setStepForm((p) => ({ ...p, time_of_day: e.target.value }))}
                                                required
                                                className="mt-1 w-full border border-[#F2EFE9]/15 bg-[#090807] px-2.5 py-1.5 font-mono text-xs text-[#F2EFE9] outline-none focus:border-[#D95D24]"
                                            />
                                        </div>
                                    </div>

                                    <div className="flex flex-wrap items-center gap-2">
                                        {[
                                            { id: 'daily', label: 'Daily' },
                                            { id: 'weekdays', label: 'Specific Days' },
                                            { id: 'interval', label: 'Every N Days' },
                                        ].map((opt) => (
                                            <button
                                                key={opt.id}
                                                type="button"
                                                onClick={() => setStepForm((p) => ({ ...p, schedule_type: opt.id }))}
                                                className={`border px-2.5 py-1 font-mono text-[11px] transition-colors ${
                                                    stepForm.schedule_type === opt.id
                                                        ? 'border-[#D95D24] bg-[#D95D24]/20 text-[#F2EFE9]'
                                                        : 'border-[#F2EFE9]/14 text-[#8E867D] hover:text-[#F2EFE9]'
                                                }`}
                                            >
                                                {opt.label}
                                            </button>
                                        ))}
                                    </div>

                                    {stepForm.schedule_type === 'weekdays' && (
                                        <div className="flex flex-wrap gap-1.5">
                                            {WEEKDAYS.map((d) => {
                                                const active = stepForm.days_of_week.includes(d.key);
                                                return (
                                                    <button
                                                        key={d.key}
                                                        type="button"
                                                        onClick={() => toggleWeekday(d.key)}
                                                        className={`border px-2 py-1 font-mono text-[11px] transition-colors ${
                                                            active
                                                                ? 'border-[#D95D24] bg-[#D95D24] font-semibold text-[#060606]'
                                                                : 'border-[#F2EFE9]/14 bg-[#090807] text-[#8E867D] hover:text-[#F2EFE9]'
                                                        }`}
                                                    >
                                                        {d.label}
                                                    </button>
                                                );
                                            })}
                                        </div>
                                    )}

                                    {stepForm.schedule_type === 'interval' && (
                                        <div className="flex items-center gap-2 font-mono text-xs text-[#CFC9BF]">
                                            <span>Repeat every</span>
                                            <input
                                                type="number"
                                                min={2}
                                                max={30}
                                                value={stepForm.interval_days}
                                                onChange={(e) => setStepForm((p) => ({ ...p, interval_days: e.target.value }))}
                                                className="w-16 border border-[#F2EFE9]/15 bg-[#090807] px-2 py-1 text-center text-[#F2EFE9] outline-none focus:border-[#D95D24]"
                                            />
                                            <span>days (2 = alternate days)</span>
                                        </div>
                                    )}

                                    <div className="grid gap-3 sm:grid-cols-3">
                                        <div className="sm:col-span-2">
                                            <label className="block font-mono text-[10px] uppercase text-[#A8A096]">
                                                Dosage / Notes (optional)
                                            </label>
                                            <input
                                                type="text"
                                                value={stepForm.notes}
                                                onChange={(e) => setStepForm((p) => ({ ...p, notes: e.target.value }))}
                                                placeholder="e.g. Leave on scalp 5 mins / Take after breakfast"
                                                className="mt-1 w-full border border-[#F2EFE9]/15 bg-[#090807] px-2.5 py-1.5 text-xs text-[#F2EFE9] outline-none focus:border-[#D95D24]"
                                            />
                                        </div>
                                        <div>
                                            <label className="block font-mono text-[10px] uppercase text-[#A8A096]">
                                                Course Days (optional)
                                            </label>
                                            <input
                                                type="number"
                                                min={1}
                                                max={365}
                                                value={stepForm.duration_days}
                                                onChange={(e) => setStepForm((p) => ({ ...p, duration_days: e.target.value }))}
                                                placeholder="e.g. 30"
                                                className="mt-1 w-full border border-[#F2EFE9]/15 bg-[#090807] px-2.5 py-1.5 font-mono text-xs text-[#F2EFE9] outline-none focus:border-[#D95D24]"
                                            />
                                        </div>
                                    </div>

                                    <div className="flex justify-end gap-2 font-mono text-xs">
                                        <button
                                            type="button"
                                            onClick={() => setAddingForRoutineId(null)}
                                            className="border border-[#F2EFE9]/15 px-3 py-1 text-[#8E867D] hover:text-[#F2EFE9]"
                                        >
                                            Cancel
                                        </button>
                                        <button
                                            type="submit"
                                            className="border border-[#D95D24] bg-[#D95D24] px-3 py-1 font-semibold text-[#060606] hover:bg-[#E86B30]"
                                        >
                                            Save Step
                                        </button>
                                    </div>
                                </form>
                            )}

                            {/* STEPS LIST */}
                            <div className="mt-3 space-y-2">
                                {(routine.steps || []).length === 0 ? (
                                    <p className="text-xs text-[#6E675F]">
                                        No steps added yet — click &ldquo;Add Step&rdquo; or tell ORBIT in chat.
                                    </p>
                                ) : (
                                    routine.steps.map((step) => (
                                        <div
                                            key={step.id}
                                            className="flex items-center justify-between gap-3 border border-[#F2EFE9]/10 bg-[#0F0E0D] px-3 py-2"
                                        >
                                            <div className="min-w-0 flex-1">
                                                <div className="flex flex-wrap items-center gap-2">
                                                    <span className="text-xs font-medium text-[#F2EFE9]">
                                                        {step.title}
                                                    </span>
                                                    <span className="border border-[#D95D24]/40 bg-[#D95D24]/10 px-1.5 py-0.5 font-mono text-[10px] text-[#FF944D]">
                                                        {step.schedule_label} · {step.time_label}
                                                    </span>
                                                    {step.days_remaining !== null && step.days_remaining !== undefined && (
                                                        <span className="border border-[#F2EFE9]/12 px-1.5 py-0.5 font-mono text-[10px] text-[#8E867D]">
                                                            {step.days_remaining > 0 ? `${step.days_remaining}d left` : 'course ended'}
                                                        </span>
                                                    )}
                                                </div>
                                                {step.notes && (
                                                    <p className="mt-0.5 text-[11px] text-[#8E867D]">{step.notes}</p>
                                                )}
                                            </div>
                                            <button
                                                type="button"
                                                onClick={() => handleDeleteStep(step.id)}
                                                title="Delete step"
                                                className="shrink-0 p-1 text-[#6E675F] hover:text-[#EF4444]"
                                            >
                                                <Trash2 size={13} />
                                            </button>
                                        </div>
                                    ))
                                )}
                            </div>
                        </div>
                    );
                })}
            </div>
        </div>
    );
}
