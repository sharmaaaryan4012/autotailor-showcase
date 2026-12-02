<div class="header">
  <h1>{{ candidate_name | default("John Doe") }}</h1>
  <p>{{ phone | default("+1 (555) 019-2834") }} &bull; <a href="mailto:{{ email | default('john.doe@university.edu') }}">{{ email | default('john.doe@university.edu') }}</a> &bull; <a href="https://{{ website | default('johndoe.dev') }}">{{ website | default('johndoe.dev') }}</a> &bull; <a href="https://{{ linkedin_url | default('linkedin.com/in/johndoe') }}">{{ linkedin_url | default('linkedin.com/in/johndoe') }}</a></p>
</div>

<h2>Education</h2>
<div class="row bold"><span>{{ university_1 | default("State University, College of Engineering") }}</span><span>{{ grad_date_1 | default("May 2026") }}</span></div>
<div class="row"><span>{{ degree_1 | default("Bachelor of Science in Computer Science") }}</span><span>{{ gpa_1 | default("GPA: 3.80/4.00") }}</span></div>
<ul>
  <li><!-- ID: EDU_01 --> <strong>Coursework:</strong> Machine Learning, Distributed Systems, Databases, Computer Networks, Algorithms</li>
  <li><!-- ID: EDU_02 --> <strong>Teaching Assistant:</strong> Led weekly labs for 60 students in Data Structures for three semesters</li>
  <li><!-- ID: EDU_03 --> <strong>Hackathon:</strong> First place out of 80 teams at the university AI hackathon for a campus transit assistant</li>
</ul>

<h2>Skills</h2>
<div class="skills-row"><div class="skills-category">Languages:</div><div><!-- ID: SKILLS_LANG --> Python, Java, JavaScript, SQL</div></div>
<div class="skills-row"><div class="skills-category">Software Engineering:</div><div><!-- ID: SKILLS_SWE --> FastAPI, Docker, Git, PostgreSQL</div></div>
<div class="skills-row"><div class="skills-category">AI & Machine Learning:</div><div><!-- ID: SKILLS_AI_ML --> PyTorch, scikit-learn, pandas</div></div>
<div class="skills-row"><div class="skills-category">Certifications:</div><div><!-- ID: SKILLS_CERT --> AWS Certified Cloud Practitioner</div></div>

<h2>Experience</h2>
<div class="row bold"><span>Acme Analytics</span><span>Chicago, IL</span></div>
<div class="row"><span>Machine Learning Intern</span><span>Jan 2026 &ndash; May 2026</span></div>
<ul>
  <li><!-- ID: ACME_01 --> Trained a gradient-boosted churn model on 2M customer events, lifting retention-campaign precision by 18%</li>
  <li><!-- ID: ACME_02 --> Built a PyTorch text classifier that routes support tickets to 12 queues, cutting manual triage by 30%</li>
  <li><!-- ID: ACME_03 --> Automated weekly model monitoring with scheduled Python jobs, alerting on data drift before it hit KPIs</li>
</ul>
<div class="row bold"><span>Globex Corporation</span><span>Austin, TX</span></div>
<div class="row"><span>Software Engineering Intern</span><span>Jun 2025 &ndash; Aug 2025</span></div>
<ul>
  <li><!-- ID: GLOBEX_01 --> Shipped a FastAPI service for invoice reconciliation handling 40,000 requests a day with p95 under 120ms</li>
  <li><!-- ID: GLOBEX_02 --> Designed PostgreSQL schemas and migrations for a billing ledger used by three internal teams</li>
  <li><!-- ID: GLOBEX_03 --> Containerized four legacy services with Docker and added CI checks that caught 25 regressions pre-merge</li>
  <li><!-- ID: GLOBEX_04 --> Wrote a React dashboard for finance ops that replaced a spreadsheet workflow updated by hand each week</li>
</ul>
<div class="row bold"><span>Initech Labs</span><span>Remote</span></div>
<div class="row"><span>Data Science Intern</span><span>Jun 2024 &ndash; Aug 2024</span></div>
<ul>
  <li><!-- ID: INITECH_01 --> Ran A/B test analysis in SQL and R for a pricing experiment across 150,000 users, informing a 4% price change</li>
  <li><!-- ID: INITECH_02 --> Built a pandas pipeline that cleaned and joined five data sources into a daily reporting table</li>
  <li><!-- ID: INITECH_03 --> Presented forecasting results to product leadership, leading to a revised quarterly inventory plan</li>
</ul>

<h2>Projects</h2>
<!-- ID: PROJECTS_START -->
