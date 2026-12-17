import { useEffect, useState } from 'react'
import { AuthPanel } from './components/AuthPanel'
import { BackgroundFX } from './components/BackgroundFX'
import { Footer } from './components/Footer'
import { Header } from './components/Header'
import { Loader } from './components/Loader'
import { ModeLever } from './components/ModeLever'
import { UserBar } from './components/UserBar'
import { Workspace } from './components/Workspace'
import { useAuth } from './hooks/useAuth'
import type { AppMode } from './types'
import './App.css'

function App() {
  const { user, authenticate, logout, expire } = useAuth()
  const [mode, setMode] = useState<AppMode>('assistant')

  useEffect(() => {
    document.documentElement.dataset.mode = mode
  }, [mode])

  return (
    <>
      <BackgroundFX mode={mode} />
      <div className="app" data-mode={mode}>
        <ModeLever mode={mode} onChange={setMode} />
        {user && <UserBar user={user} onLogout={logout} />}
        <Header mode={mode} />
        {user === undefined ? (
          <div className="app__center">
            <Loader />
          </div>
        ) : user === null ? (
          <div className="app__center">
            <AuthPanel onSubmit={authenticate} />
          </div>
        ) : (
          <Workspace onExpired={expire} mode={mode} />
        )}
        <Footer />
      </div>
    </>
  )
}

export default App
