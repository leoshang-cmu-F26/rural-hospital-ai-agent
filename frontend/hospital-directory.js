(() => {
    const stateSelect = document.getElementById("directory-state");
    const search = document.getElementById("directory-search");
    const results = document.getElementById("directory-results");
    const status = document.getElementById("directory-status");
    const retry = document.getElementById("directory-retry");
    const selection = document.getElementById("directory-selection");
    const investigate = document.getElementById("run-investigation");
    const investigationHint = document.getElementById("investigation-hint");
    const directoryActions = document.getElementById("directory-actions");
    const limit = 12;
    let hospitals = [];
    let matches = [];
    let selected = null;
    let activeIndex = -1;
    let request;

    async function fetchDirectory(path, signal) {
        const response = await fetch("/hospitals/directory/" + path, { signal });
        if (!response.ok) {
            throw new Error("Hospital directory request failed.");
        }
        return response.json();
    }

    function showFailure(action) {
        status.textContent = "The imported hospital directory is unavailable.";
        retry.onclick = action;
        retry.hidden = false;
    }

    async function loadStates() {
        retry.hidden = true;
        status.textContent = "Loading imported states…";
        try {
            const states = await fetchDirectory("states");
            stateSelect.replaceChildren(...states.map((state) => new Option(state, state)));
            stateSelect.disabled = !states.length;
            if (states.length) {
                await loadHospitals();
            } else {
                status.textContent = "No state hospital directories have been imported.";
            }
        } catch {
            showFailure(loadStates);
        }
    }

    async function loadHospitals() {
        request?.abort();
        const controller = new AbortController();
        request = controller;
        search.value = "";
        search.disabled = true;
        closeResults();
        retry.hidden = true;
        status.textContent = "Loading hospitals…";
        try {
            const rows = await fetchDirectory("by-state/" + encodeURIComponent(stateSelect.value), controller.signal);
            if (controller.signal.aborted) {
                return;
            }
            hospitals = rows.sort((a, b) => a.facility_name.localeCompare(b.facility_name)
                || a.facility_id.localeCompare(b.facility_id));
            search.disabled = false;
            status.textContent = hospitals.length.toLocaleString() + " hospitals in the imported directory.";
        } catch {
            if (!controller.signal.aborted) {
                showFailure(loadHospitals);
            }
        }
    }

    function normalize(value) {
        return value.normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase()
            .replace(/[^a-z0-9]+/g, " ").trim();
    }

    function location(hospital) {
        return [hospital.citytown, hospital.state, hospital.zip_code].filter(Boolean).join(" ");
    }

    function showResults() {
        const tokens = normalize(search.value).split(" ").filter(Boolean);
        const matchingRows = hospitals.filter((hospital) => {
            const haystack = normalize([hospital.facility_name, location(hospital),
                hospital.countyparish, hospital.facility_id].join(" "));
            return tokens.every((token) => haystack.includes(token));
        });
        closeResults();
        matches = matchingRows.slice(0, limit);
        results.replaceChildren(...matches.map((hospital, index) => {
            const option = document.createElement("li");
            option.id = "hospital-option-" + index;
            option.setAttribute("role", "option");
            option.setAttribute("aria-selected", "false");
            const name = document.createElement("strong");
            name.textContent = hospital.facility_name;
            const details = document.createElement("span");
            details.textContent = location(hospital) + " · CCN " + hospital.facility_id;
            option.append(name, details);
            option.addEventListener("mousedown", (event) => event.preventDefault());
            option.addEventListener("click", () => chooseHospital(hospital));
            return option;
        }));
        results.hidden = !matches.length;
        search.setAttribute("aria-expanded", String(!!matches.length));
        if (!matches.length) {
            status.textContent = "No hospitals match this search.";
        } else if (matchingRows.length > limit) {
            status.textContent = "Showing " + limit + " of " + matchingRows.length + " matches. Type to narrow.";
        } else {
            status.textContent = matchingRows.length + (matchingRows.length === 1 ? " match." : " matches.");
        }
    }

    function closeResults() {
        results.hidden = true;
        search.setAttribute("aria-expanded", "false");
        search.removeAttribute("aria-activedescendant");
        results.children[activeIndex]?.setAttribute("aria-selected", "false");
        activeIndex = -1;
    }

    function setSelection(hospital) {
        selected = hospital;
        selection.hidden = !hospital;
        investigate.disabled = !hospital;
        investigationHint.hidden = !!hospital;
        directoryActions.hidden = !hospital;
    }

    function chooseHospital(hospital) {
        if (sendButton.disabled) {
            return;
        }
        setSelection(hospital);
        search.value = hospital.facility_name;
        closeResults();
        status.textContent = "Hospital selected.";
        document.getElementById("selection-name").textContent = hospital.facility_name;
        document.getElementById("selection-details").textContent =
            location(hospital) + " · CCN " + hospital.facility_id;
        currentFacility = {
            facility_name: hospital.facility_name,
            facility_id: hospital.facility_id,
            address: hospital.address,
            city: hospital.citytown,
            state: hospital.state,
            zip_code: hospital.zip_code
        };
        comparisonFacilities = [];
        updateCurrentFacility();
    }

    search.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && !results.hidden) {
            event.preventDefault();
            closeResults();
        } else if (event.key === "Enter" && activeIndex >= 0) {
            event.preventDefault();
            chooseHospital(matches[activeIndex]);
        } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault();
            if (results.hidden) {
                showResults();
            }
            if (!matches.length) {
                return;
            }
            const step = event.key === "ArrowDown" ? 1 : -1;
            results.children[activeIndex]?.setAttribute("aria-selected", "false");
            activeIndex = activeIndex < 0 && step < 0 ? matches.length - 1
                : (activeIndex + step + matches.length) % matches.length;
            const option = results.children[activeIndex];
            option.setAttribute("aria-selected", "true");
            search.setAttribute("aria-activedescendant", option.id);
            option.scrollIntoView({ block: "nearest" });
        }
    });

    stateSelect.addEventListener("change", () => {
        setSelection(null);
        loadHospitals();
    });
    search.addEventListener("input", () => {
        setSelection(null);
        showResults();
    });
    search.addEventListener("focus", showResults);
    search.addEventListener("click", () => {
        if (results.hidden) {
            showResults();
        }
    });
    search.addEventListener("blur", closeResults);
    chatBox.addEventListener("chat-cleared", () => {
        if (selected && search.value === selected.facility_name) {
            search.value = "";
        }
        setSelection(null);
        closeResults();
        if (!search.disabled) {
            status.textContent = hospitals.length.toLocaleString() + " hospitals in the imported directory.";
        }
    });
    for (const button of [investigate, ...directoryActions.querySelectorAll("[data-question]")]) {
        button.addEventListener("click", () => {
            if (selected && !sendButton.disabled) {
                messageInput.value = button.dataset.question + " CMS hospital CCN " + selected.facility_id
                    + " (" + selected.facility_name + ", " + selected.state + ").";
                chatBox.scrollIntoView({ block: "nearest" });
                sendMessage();
            }
        });
    }

    loadStates();
})();
