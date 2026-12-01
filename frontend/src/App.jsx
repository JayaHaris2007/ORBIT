import { BrowserRouter as Router, Routes, Route } from 'react-router-dom';
import { AuthProvider } from './context/AuthContext';
import { AppDataProvider } from './context/AppDataContext';
import { OrbitBrainProvider } from './context/OrbitBrainContext';
import ErrorBoundary from './components/ErrorBoundary';
import OrbitWorkspace from './pages/OrbitWorkspace';

function App() {
    return (
        <AuthProvider>
            <AppDataProvider>
                <OrbitBrainProvider>
                    <Router>
                        <ErrorBoundary>
                            <Routes>
                                <Route path="/*" element={<OrbitWorkspace />} />
                            </Routes>
                        </ErrorBoundary>
                    </Router>
                </OrbitBrainProvider>
            </AppDataProvider>
        </AuthProvider>
    );
}

export default App;
