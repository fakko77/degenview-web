
export function ms_or_hidden(ms) {
    return new Promise((resolve) => {
        const end = () => {
            clearTimeout(timer);
            document.removeEventListener("visibilitychange", look);
            resolve();
        };
        const look = () => { if (document.hidden) end(); };
        const timer = setTimeout(end, ms);
        document.addEventListener("visibilitychange", look);
    });
}
