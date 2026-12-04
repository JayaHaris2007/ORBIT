import {
    BarChart2,
    Bell,
    CalendarClock,
    CheckSquare,
    GraduationCap,
    ListTodo,
    Settings as SettingsIcon,
} from 'lucide-react';

export const SECTION_META = {
    tasks: {
        id: 'tasks',
        code: '01',
        label: 'Tasks',
        subtitle: 'Active priorities & checklists',
        icon: ListTodo,
        askPrompt: 'Summarize my open tasks and suggest what to tackle first.',
    },
    habits: {
        id: 'habits',
        code: '02',
        label: 'Habits',
        subtitle: 'Daily discipline & streaks',
        icon: CheckSquare,
        askPrompt: 'Give me a quick check-in on my habits today.',
    },
    routines: {
        id: 'routines',
        code: '03',
        label: 'Routines',
        subtitle: 'Day & time schedules, meds & self-care regimens',
        icon: CalendarClock,
        askPrompt: "What's on my routine schedule today?",
    },
    reminders: {
        id: 'reminders',
        code: '04',
        label: 'Reminders & Memory',
        subtitle: 'Scheduled nudges & long-term memory',
        icon: Bell,
        askPrompt: 'What upcoming reminders and key memories do you have for me?',
    },
    learning: {
        id: 'learning',
        code: '05',
        label: 'Learning',
        subtitle: 'Roadmaps, modules & topic progress',
        icon: GraduationCap,
        askPrompt: 'What should I study next based on my learning roadmaps?',
    },
    analytics: {
        id: 'analytics',
        code: '06',
        label: 'Analytics',
        subtitle: 'Momentum, streaks & completion telemetry',
        icon: BarChart2,
        askPrompt: 'Analyze my recent productivity momentum across habits, tasks, and learning.',
    },
    settings: {
        id: 'settings',
        code: '07',
        label: 'Settings',
        subtitle: 'Preferences, theme, API & runtime',
        icon: SettingsIcon,
        askPrompt: null,
    },
};

export const SECTION_ORDER = ['tasks', 'habits', 'routines', 'reminders', 'learning', 'analytics', 'settings'];
